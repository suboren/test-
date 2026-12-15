"""資料庫層（規格 module_1）：PostgreSQL 9 張表 + R01–R08 自動化飛輪。

DATABASE_URL 未設定時全部 no-op，Bot 照常運作（試算表模式）。
設定後：每個 LINE 事件 upsert 使用者、寫 interaction_events、累計 lead_score、
依規則打標籤；cron 端點評估 R05–R08 並回傳要推播的動作。
"""
import json
import logging
import os
import secrets
import string
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional

from sqlalchemy import (
    JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text,
    create_engine, select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

logger = logging.getLogger(__name__)

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Agent(Base):
    __tablename__ = "agents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(100))
    agent_line_user_id: Mapped[str] = mapped_column(String(64), unique=True)
    referral_code: Mapped[str] = mapped_column(String(32), unique=True)
    calendar_url: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    line_user_id: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    assigned_agent_id: Mapped[Optional[str]] = mapped_column(ForeignKey("agents.id"), nullable=True)
    binding_status: Mapped[str] = mapped_column(String(20), default="unbound")
    lead_score: Mapped[int] = mapped_column(Integer, default=0)
    lifecycle_stage: Mapped[str] = mapped_column(String(20), default="guest")
    last_active_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class HouseholdMember(Base):
    __tablename__ = "household_members"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    relation: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(100))
    birth_date: Mapped[date] = mapped_column(Date)
    gender: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    occupation_risk_level: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_primary_earner: Mapped[bool] = mapped_column(Boolean, default=False)


class Tag(Base):
    __tablename__ = "tags"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(100))
    category: Mapped[str] = mapped_column(String(30))


class UserTag(Base):
    __tablename__ = "user_tags"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    tag_id: Mapped[int] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(30))
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Policy(Base):
    __tablename__ = "policies"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    insured_member_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("household_members.id"), nullable=True)
    source_type: Mapped[str] = mapped_column(String(20))
    insurer_name: Mapped[str] = mapped_column(String(100))
    policy_number_masked: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    product_category: Mapped[str] = mapped_column(String(30), default="medical")
    product_name: Mapped[str] = mapped_column(String(150))
    policy_status: Mapped[str] = mapped_column(String(20), default="active")
    annual_premium: Mapped[float] = mapped_column(Float, default=0)
    payment_freq: Mapped[str] = mapped_column(String(15), default="annual")
    next_billing_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    expiry_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    coverage_summary_json: Mapped[dict] = mapped_column(JSON, default=dict)


class InteractionEvent(Base):
    __tablename__ = "interaction_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    event_type: Mapped[str] = mapped_column(String(50))
    event_key: Mapped[str] = mapped_column(String(80))
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    score_delta: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ClaimRequest(Base):
    __tablename__ = "claims_and_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    policy_id: Mapped[Optional[str]] = mapped_column(ForeignKey("policies.id"), nullable=True)
    request_type: Mapped[str] = mapped_column(String(20))
    stage_status: Mapped[str] = mapped_column(String(30))
    detail_json: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AutomationRule(Base):
    __tablename__ = "automation_rules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_code: Mapped[str] = mapped_column(String(20), unique=True)
    rule_name: Mapped[str] = mapped_column(String(100))
    trigger_mode: Mapped[str] = mapped_column(String(20))
    condition_json: Mapped[dict] = mapped_column(JSON, default=dict)
    actions_json: Mapped[dict] = mapped_column(JSON, default=dict)
    cooldown_hours: Mapped[int] = mapped_column(Integer, default=24)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class RuleExecution(Base):
    """冷卻追蹤：同一規則對同一使用者在 cooldown 內不重複觸發。"""
    __tablename__ = "rule_executions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_code: Mapped[str] = mapped_column(String(20))
    user_id: Mapped[str] = mapped_column(String(36))
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


RULE_SEED = [
    ("R01", "歸戶與首迎", "event", 0), ("R02", "高意願商機警報", "event", 24),
    ("R03", "就醫前理賠預審聯動", "event", 12), ("R04", "碎片化旅平險卡位", "event", 72),
    ("R05", "繳費與續保預警", "cron", 168), ("R06", "家庭人生節點雷達", "cron", 8760),
    ("R07", "沉睡客戶低打擾喚醒", "cron", 2160), ("R08", "核保照會催補件", "cron", 48),
]
TAG_SEED = [
    ("source_referral", "業務員推薦", "source"), ("intent_high", "高意願", "intent"),
    ("service_preclaim", "理賠預審", "behavior"), ("scene_travel", "旅平險場景", "need"),
    ("dormant", "沉睡客戶", "behavior"),
]
# 事件 → lead_score 加分
EVENT_SCORES = {
    "follow": 5, "menu_clicked": 2, "question_asked": 5, "calc_completed": 20,
    "ocr_uploaded": 30, "preclaim_queried": 30, "contact_requested": 40,
}


class Database:
    def __init__(self, url: str = ""):
        self.url = url or DATABASE_URL
        self.engine = None
        self.Session = None
        if self.url:
            self.engine = create_engine(self.url, pool_pre_ping=True)
            self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    @property
    def enabled(self) -> bool:
        return self.engine is not None

    def init(self) -> None:
        if not self.enabled:
            return
        Base.metadata.create_all(self.engine)
        with self.Session() as s:
            for code, name, mode, cooldown in RULE_SEED:
                if not s.scalar(select(AutomationRule).where(AutomationRule.rule_code == code)):
                    s.add(AutomationRule(rule_code=code, rule_name=name, trigger_mode=mode,
                                         cooldown_hours=cooldown))
            for code, name, cat in TAG_SEED:
                if not s.scalar(select(Tag).where(Tag.code == code)):
                    s.add(Tag(code=code, name=name, category=cat))
            s.commit()
        logger.info("資料庫初始化完成（9 張表 + 規則/標籤種子）")

    # ---------------------------------------------------------------- 使用者/事件
    def upsert_user(self, line_user_id: str) -> Optional[User]:
        if not self.enabled or not line_user_id:
            return None
        with self.Session() as s:
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            if not user:
                user = User(line_user_id=line_user_id)
                s.add(user)
            user.last_active_at = _now()
            s.commit()
            return user

    def _add_tag(self, s, user: User, code: str, source: str) -> None:
        tag = s.scalar(select(Tag).where(Tag.code == code))
        if tag and not s.scalar(select(UserTag).where(
                UserTag.user_id == user.id, UserTag.tag_id == tag.id)):
            s.add(UserTag(user_id=user.id, tag_id=tag.id, source=source))

    def _cooldown_ok(self, s, rule_code: str, user_id: str) -> bool:
        rule = s.scalar(select(AutomationRule).where(AutomationRule.rule_code == rule_code))
        if not rule or not rule.is_enabled:
            return False
        last = s.scalar(select(RuleExecution).where(
            RuleExecution.rule_code == rule_code, RuleExecution.user_id == user_id)
            .order_by(RuleExecution.executed_at.desc()))
        if last and last.executed_at.replace(tzinfo=timezone.utc) > \
                _now() - timedelta(hours=rule.cooldown_hours):
            return False
        s.add(RuleExecution(rule_code=rule_code, user_id=user_id))
        return True

    def log_event(self, line_user_id: str, event_type: str, event_key: str = "",
                  payload: Optional[dict] = None) -> List[dict]:
        """記錄事件、加分、評估事件型規則 R01–R04，回傳待執行 actions。"""
        if not self.enabled or not line_user_id:
            return []
        actions: List[dict] = []
        try:
            with self.Session() as s:
                user = s.scalar(select(User).where(User.line_user_id == line_user_id))
                if not user:
                    user = User(line_user_id=line_user_id)
                    s.add(user)
                    s.flush()
                user.last_active_at = _now()
                delta = EVENT_SCORES.get(event_type, 0)
                user.lead_score = (user.lead_score or 0) + delta
                if user.lifecycle_stage == "guest" and user.lead_score >= 20:
                    user.lifecycle_stage = "lead"
                s.add(InteractionEvent(user_id=user.id, event_type=event_type,
                                       event_key=event_key or event_type,
                                       payload_json=payload or {}, score_delta=delta))
                agent = s.get(Agent, user.assigned_agent_id) if user.assigned_agent_id else None

                # R01 歸戶與首迎
                ref = (payload or {}).get("referral_code")
                if event_type == "follow" and ref:
                    found = s.scalar(select(Agent).where(
                        Agent.referral_code == ref, Agent.is_active.is_(True)))
                    if found:
                        user.assigned_agent_id = found.id
                        agent = found
                        self._add_tag(s, user, "source_referral", "rule_engine")
                        actions.append({"type": "welcome_agent_card", "to": line_user_id,
                                        "agent_name": found.name})
                # R02 高意願商機警報
                if event_type in ("calc_completed", "ocr_uploaded") and \
                        (user.lead_score >= 60 or event_type == "ocr_uploaded"):
                    self._add_tag(s, user, "intent_high", "rule_engine")
                    if agent and self._cooldown_ok(s, "R02", user.id):
                        actions.append({"type": "notify_agent", "to": agent.agent_line_user_id,
                                        "flex": {"kind": "r02_agent_alert", "title": "🔥 高意願商機警報"},
                                        "event_type": event_type, "lead_score": user.lead_score,
                                        "user_line_id": line_user_id,
                                        "text": f"🔥 高意願商機：客戶 lead_score={user.lead_score}，"
                                                f"剛完成{'保單上傳' if event_type == 'ocr_uploaded' else '健診試算'}，建議主動聯繫。"})
                # R03 理賠預審聯動
                if event_type == "preclaim_queried":
                    self._add_tag(s, user, "service_preclaim", "rule_engine")
                    s.add(ClaimRequest(user_id=user.id, request_type="pre_claim",
                                       stage_status="estimated", detail_json=payload or {}))
                    if agent and self._cooldown_ok(s, "R03", user.id):
                        actions.append({"type": "notify_agent", "to": agent.agent_line_user_id,
                                        "text": "🏥 客戶剛完成就醫前理賠預審，建議入院前主動關懷確認。"})
                # R04 旅平險卡位
                if event_type == "menu_clicked" and event_key == "travel_helper":
                    has_travel = s.scalar(select(Policy).where(
                        Policy.owner_user_id == user.id, Policy.product_category == "travel",
                        Policy.policy_status == "active"))
                    if not has_travel and self._cooldown_ok(s, "R04", user.id):
                        self._add_tag(s, user, "scene_travel", "rule_engine")
                        actions.append({"type": "send_user", "to": line_user_id,
                                        "flex": {"kind": "r04_travel"},
                                        "text": "✈️ 出國前別忘了旅平險！需要我幫您試算保障與保費嗎？回覆「旅平險試算」即可。"})
                s.commit()
        except Exception:
            logger.exception("資料庫事件記錄失敗（不影響 Bot 回覆）")
            return []
        return actions

    # ---------------------------------------------------------------- cron 規則 R05–R08
    def evaluate_cron_rules(self, today: Optional[date] = None) -> List[dict]:
        if not self.enabled:
            return []
        today = today or date.today()
        actions: List[dict] = []
        with self.Session() as s:
            users = {u.id: u for u in s.scalars(select(User))}
            agents = {a.id: a for a in s.scalars(select(Agent))}

            def agent_of(user):
                return agents.get(user.assigned_agent_id) if user and user.assigned_agent_id else None

            # R05 繳費/續保預警
            for p in s.scalars(select(Policy).where(Policy.policy_status == "active")):
                user = users.get(p.owner_user_id)
                if not user:
                    continue
                due_billing = p.next_billing_date and (p.next_billing_date - today).days == 7
                due_expiry = p.expiry_date and (p.expiry_date - today).days == 30
                if (due_billing or due_expiry) and self._cooldown_ok(s, "R05", user.id):
                    what = "保費繳納" if due_billing else "保單續保"
                    due = p.next_billing_date if due_billing else p.expiry_date
                    actions.append({"type": "send_user", "to": user.line_user_id,
                                    "flex": {"kind": "r05_billing", "insurer": p.insurer_name,
                                             "product": p.product_name, "what": what,
                                             "due_date": due.isoformat() if due else ""},
                                    "text": f"⏰ 提醒：您的{p.insurer_name}「{p.product_name}」"
                                            f"{what}日將至，請留意繳費通知。"})
            # R06 人生節點（子女滿15歲前60天、滿65歲前60天）
            for m in s.scalars(select(HouseholdMember)):
                user = users.get(m.owner_user_id)
                if not user:
                    continue
                for age in (15, 65):
                    try:
                        milestone = m.birth_date.replace(year=m.birth_date.year + age)
                    except ValueError:
                        continue
                    if (milestone - today).days == 60 and self._cooldown_ok(s, "R06", user.id):
                        agent = agent_of(user)
                        if agent:
                            actions.append({"type": "notify_agent", "to": agent.agent_line_user_id,
                                            "text": f"🎂 人生節點：客戶家庭成員將滿 {age} 歲，"
                                                    "建議檢視保障規劃。"})
            # R07 沉睡喚醒
            for user in users.values():
                last = user.last_active_at
                if last and last.replace(tzinfo=timezone.utc) < _now() - timedelta(days=90) \
                        and user.lifecycle_stage != "churned" \
                        and self._cooldown_ok(s, "R07", user.id):
                    user.lifecycle_stage = "dormant"
                    self._add_tag(s, user, "dormant", "rule_engine")
                    actions.append({"type": "send_user", "to": user.line_user_id,
                                    "flex": {"kind": "r07_reactivation"},
                                    "text": "👋 好久不見！最近有新的保障需求或想做保單健診嗎？"
                                            "輸入「保單健診」即可查看您的保障摘要。"})
            # R08 核保催補件（underwriting 超過3天）
            for p in s.scalars(select(Policy).where(Policy.policy_status == "underwriting")):
                user = users.get(p.owner_user_id)
                if user and self._cooldown_ok(s, "R08", user.id):
                    actions.append({"type": "send_user", "to": user.line_user_id,
                                    "text": f"📄 提醒：您的{p.insurer_name}「{p.product_name}」"
                                            "核保補件已等待多日，請盡快補齊文件以免影響承保。"})
            s.commit()
        return actions

    # ---------------------------------------------------------------- 顧問/推薦碼
    @staticmethod
    def _gen_referral_code() -> str:
        alphabet = "".join(c for c in string.ascii_uppercase + string.digits
                           if c not in "0O1IL")
        return "".join(secrets.choice(alphabet) for _ in range(6))

    def register_agent(self, line_user_id: str, name: str = "") -> Optional[dict]:
        """顧問註冊：建立/更新 agents 列並產生唯一 6 碼推薦碼。DB 未啟用回 None。"""
        if not self.enabled or not line_user_id:
            return None
        with self.Session() as s:
            agent = s.scalar(select(Agent).where(Agent.agent_line_user_id == line_user_id))
            created = agent is None
            if created:
                code = self._gen_referral_code()
                while s.scalar(select(Agent).where(Agent.referral_code == code)):
                    code = self._gen_referral_code()
                agent = Agent(name=name or "專屬顧問", agent_line_user_id=line_user_id,
                              referral_code=code)
                s.add(agent)
            else:
                agent.is_active = True
                if name:
                    agent.name = name
                if not agent.referral_code:
                    agent.referral_code = self._gen_referral_code()
            s.commit()
            return {"referral_code": agent.referral_code, "name": agent.name,
                    "created": created}

    def get_agent(self, line_user_id: str) -> Optional[dict]:
        if not self.enabled or not line_user_id:
            return None
        with self.Session() as s:
            agent = s.scalar(select(Agent).where(
                Agent.agent_line_user_id == line_user_id, Agent.is_active.is_(True)))
            if not agent:
                return None
            clients = len(list(s.scalars(select(User.id).where(
                User.assigned_agent_id == agent.id))))
            return {"referral_code": agent.referral_code, "name": agent.name,
                    "client_count": clients}

    def bind_referral(self, line_user_id: str, code: str) -> dict:
        """使用者輸入推薦碼：綁定顧問、打 source_referral 標籤、回通知顧問 action（R01）。"""
        if not self.enabled:
            return {"status": "db_disabled", "actions": []}
        code = (code or "").strip().upper()
        with self.Session() as s:
            agent = s.scalar(select(Agent).where(
                Agent.referral_code == code, Agent.is_active.is_(True)))
            if not agent:
                return {"status": "invalid_code", "actions": []}
            if agent.agent_line_user_id == line_user_id:
                return {"status": "self", "agent_name": agent.name, "actions": []}
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            if not user:
                user = User(line_user_id=line_user_id)
                s.add(user)
                s.flush()
            if user.assigned_agent_id == agent.id:
                return {"status": "already_bound", "agent_name": agent.name, "actions": []}
            user.assigned_agent_id = agent.id
            user.last_active_at = _now()
            self._add_tag(s, user, "source_referral", "referral_code")
            s.add(InteractionEvent(user_id=user.id, event_type="referral_bound",
                                   event_key="referral_code",
                                   payload_json={"referral_code": code}, score_delta=0))
            s.commit()
            return {"status": "bound", "agent_name": agent.name, "actions": [
                {"type": "notify_agent", "to": agent.agent_line_user_id,
                 "text": "🎉 有新客戶透過您的推薦碼加入，已綁定為您的客戶，建議主動打招呼！"}]}

    def user_policy_summary(self, line_user_id: str) -> str:
        """DB 保單摘要文字（R02 開場白/缺口分析用）；無資料回空字串。"""
        if not self.enabled or not line_user_id:
            return ""
        with self.Session() as s:
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            if not user:
                return ""
            policies = list(s.scalars(select(Policy).where(
                Policy.owner_user_id == user.id)))
            if not policies:
                return ""
            lines = [f"已建檔 {len(policies)} 筆保障："]
            for p in policies[:20]:
                cur = (p.coverage_summary_json or {}).get("currency", "TWD")
                lines.append(f"- {p.insurer_name}「{p.product_name}」({p.product_category})"
                             f" 年繳約 {p.annual_premium:,.0f} {cur}")
            return "\n".join(lines)


    def user_policies(self, line_user_id: str) -> List[dict]:
        """使用者 DB 保單清單（健診到期/繳費問答用）；未啟用/無資料回空清單。"""
        if not self.enabled or not line_user_id:
            return []
        with self.Session() as s:
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            if not user:
                return []
            return [{
                "insurer_name": p.insurer_name,
                "product_name": p.product_name,
                "policy_status": p.policy_status,
                "annual_premium": p.annual_premium,
                "next_billing_date": p.next_billing_date,
                "expiry_date": p.expiry_date,
                "paid_up": bool((p.coverage_summary_json or {}).get("paid_up")),
            } for p in s.scalars(select(Policy).where(
                Policy.owner_user_id == user.id))]

    def stats(self) -> dict:
        if not self.enabled:
            return {"db": False}
        with self.Session() as s:
            return {"db": True,
                    "users": len(list(s.scalars(select(User.id)))),
                    "events": len(list(s.scalars(select(InteractionEvent.id))))}


db = Database()
