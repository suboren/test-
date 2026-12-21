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


class Consent(Base):
    """隱私告知同意紀錄（個資法）。以 line_user_id 為鍵，同意前不建 users 列也存得下。"""
    __tablename__ = "consents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    line_user_id: Mapped[str] = mapped_column(String(64), unique=True)
    version: Mapped[str] = mapped_column(String(20))
    consented_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PrivacyDeletionRequest(Base):
    """自主刪除請求（規格 §7.7.3）：只存受控 subject reference（雜湊）、範圍、
    狀態與各步驟結果；不存原始 LINE ID、保單內容或確認碼明文。"""
    __tablename__ = "privacy_deletion_requests"
    request_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    subject_ref: Mapped[str] = mapped_column(String(64), index=True)
    scope: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(30))
    revision: Mapped[str] = mapped_column(String(64), default="0")
    confirmation_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    steps: Mapped[dict] = mapped_column(JSON, default=dict)
    error_code: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)


class AgentInvite(Base):
    """顧問一次性邀請碼：現有顧問產生、7 天有效、用過即失效。"""
    __tablename__ = "agent_invites"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    created_by: Mapped[str] = mapped_column(String(64))  # 產生者的 LINE user id
    used_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class BenefitSummaryRecord(Base):
    """保障彙總（實際給付）建檔：每位使用者一份，items 存 JSON。

    annual_premium_twd/policy_count 為報表 meta（健診 KPI 優先採用）；
    舊表缺欄位時 init() 會 ALTER 補上，不需手動 migration。
    """
    __tablename__ = "benefit_summaries"
    line_user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(20), default="manual")
    items_json: Mapped[list] = mapped_column(JSON, default=list)
    annual_premium_twd: Mapped[Optional[float]] = mapped_column(
        Float, nullable=True)
    policy_count: Mapped[Optional[int]] = mapped_column(
        Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PushLog(Base):
    """LINE push 計數（免費方案每月 200 則）：依月份+優先序統計，超額停低優先。"""
    __tablename__ = "push_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    month: Mapped[str] = mapped_column(String(7))  # Asia/Taipei 的 YYYY-MM
    priority: Mapped[str] = mapped_column(String(10))  # high / low
    kind: Mapped[str] = mapped_column(String(50), default="")
    to_line_user_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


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

    # 舊表補欄位（create_all 不會改既有表）：欄位名 -> SQL 型別
    _ADD_COLUMNS = {
        "users": {"display_name": "VARCHAR(100)"},
        "benefit_summaries": {"annual_premium_twd": "FLOAT",
                              "policy_count": "INTEGER"},
    }

    def _ensure_columns(self) -> None:
        from sqlalchemy import inspect, text
        inspector = inspect(self.engine)
        tables = set(inspector.get_table_names())
        with self.engine.begin() as conn:
            for table, columns in self._ADD_COLUMNS.items():
                if table not in tables:
                    continue
                existing = {c["name"] for c in inspector.get_columns(table)}
                for name, sql_type in columns.items():
                    if name not in existing:
                        conn.execute(text(
                            f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}"))
                        logger.info("已補欄位 %s.%s", table, name)

    def init(self) -> None:
        if not self.enabled:
            return
        Base.metadata.create_all(self.engine)
        try:
            self._ensure_columns()
        except Exception:
            logger.exception("補 DB 欄位失敗（既有功能不受影響）")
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
    def upsert_user(self, line_user_id: str,
                    display_name: Optional[str] = None) -> Optional[User]:
        if not self.enabled or not line_user_id:
            return None
        with self.Session() as s:
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            if not user:
                user = User(line_user_id=line_user_id)
                s.add(user)
            if display_name:
                user.display_name = display_name[:100]
            user.last_active_at = _now()
            s.commit()
            return user

    def set_display_name(self, line_user_id: str, display_name: str) -> bool:
        """記錄好友 LINE 顯示名稱（辨識健診資料是哪位好友的）。

        users.display_name 欄位既有 schema 已有，不需 migration。
        只在已同意隱私告知後由呼叫端寫入（同意前不建 users 列）。
        """
        if not self.enabled or not line_user_id or not display_name:
            return False
        with self.Session() as s:
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            if not user:
                user = User(line_user_id=line_user_id)
                s.add(user)
            user.display_name = display_name[:100]
            s.commit()
            return True

    def get_display_name(self, line_user_id: str) -> Optional[str]:
        if not self.enabled or not line_user_id:
            return None
        with self.Session() as s:
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            return user.display_name if user else None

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

    @staticmethod
    def agent_whitelist() -> List[str]:
        """AGENT_WHITELIST 環境變數（逗號分隔）：LINE user id 或共用邀請碼。"""
        raw = os.getenv("AGENT_WHITELIST", "")
        return [x.strip() for x in raw.split(",") if x.strip()]

    def register_agent(self, line_user_id: str, name: str = "",
                       invite_code: str = "") -> Optional[dict]:
        """顧問註冊：建立/更新 agents 列並產生唯一 6 碼推薦碼。DB 未啟用回 None。

        白名單：AGENT_WHITELIST 有設定時，新顧問需 user id 在名單內、
        附名單內的共用邀請碼、或附現有顧問產生的一次性邀請碼（INV-XXXX，
        用過即失效）；不符合回 {"status": "not_whitelisted"}。
        未設定白名單時維持開放註冊但 log 警告。現有顧問更新不受影響。
        """
        if not self.enabled or not line_user_id:
            return None
        whitelist = self.agent_whitelist()
        invite_code = (invite_code or "").strip().upper()
        with self.Session() as s:
            agent = s.scalar(select(Agent).where(Agent.agent_line_user_id == line_user_id))
            created = agent is None
            if created:
                if not whitelist:
                    logger.warning("AGENT_WHITELIST 未設定，顧問註冊開放中 user=%s", line_user_id)
                elif line_user_id not in whitelist and \
                        invite_code not in {w.upper() for w in whitelist}:
                    invite = s.scalar(select(AgentInvite).where(
                        AgentInvite.code == invite_code)) if invite_code else None
                    now = _now()
                    if (not invite or invite.used_by
                            or invite.expires_at.replace(tzinfo=timezone.utc) < now):
                        return {"status": "not_whitelisted"}
                    invite.used_by = line_user_id
                    invite.used_at = now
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
                "id": p.id,
                "insured_member_id": p.insured_member_id,
                "insurer_name": p.insurer_name,
                "product_name": p.product_name,
                "product_category": p.product_category,
                "policy_number_masked": p.policy_number_masked,
                "policy_status": p.policy_status,
                "annual_premium": p.annual_premium,
                "payment_freq": p.payment_freq,
                "next_billing_date": p.next_billing_date,
                "expiry_date": p.expiry_date,
                "coverage_summary_json": p.coverage_summary_json or {},
                "paid_up": bool((p.coverage_summary_json or {}).get("paid_up")),
            } for p in s.scalars(select(Policy).where(
                Policy.owner_user_id == user.id))]

    # ---------------------------------------------------------------- 家庭成員
    def add_household_member(self, line_user_id: str, relation: str, name: str,
                             birth_date, gender: Optional[str] = None,
                             is_primary_earner: bool = False) -> Optional[dict]:
        """新增家庭成員（家庭保單關係網）；DB 未啟用回 None。"""
        if not self.enabled or not line_user_id:
            return None
        with self.Session() as s:
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            if not user:
                user = User(line_user_id=line_user_id)
                s.add(user)
                s.flush()
            member = HouseholdMember(
                owner_user_id=user.id, relation=relation, name=name,
                birth_date=birth_date, gender=gender,
                is_primary_earner=bool(is_primary_earner))
            s.add(member)
            s.commit()
            return {"id": member.id, "relation": member.relation,
                    "name": member.name, "birth_date": member.birth_date,
                    "gender": member.gender,
                    "is_primary_earner": member.is_primary_earner}

    def household_members(self, line_user_id: str) -> List[dict]:
        """使用者的家庭成員清單；DB 未啟用/無資料回空清單。"""
        if not self.enabled or not line_user_id:
            return []
        with self.Session() as s:
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            if not user:
                return []
            return [{"id": m.id, "relation": m.relation, "name": m.name,
                     "birth_date": m.birth_date, "gender": m.gender,
                     "is_primary_earner": bool(m.is_primary_earner)}
                    for m in s.scalars(select(HouseholdMember).where(
                        HouseholdMember.owner_user_id == user.id))]

    def assign_policy_insured(self, line_user_id: str, policy_id: str,
                              member_id: Optional[str],
                              applicant_label: str = "本人") -> bool:
        """保單歸戶：指定被保險人成員（None=本人）與要保人標記。

        同保單號碼的多項保障一併指定；驗證保單與成員皆屬該用戶。
        """
        if not self.enabled or not line_user_id or not policy_id:
            return False
        with self.Session() as s:
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            if not user:
                return False
            policy = s.get(Policy, policy_id)
            if not policy or policy.owner_user_id != user.id:
                return False
            if member_id:
                member = s.get(HouseholdMember, member_id)
                if not member or member.owner_user_id != user.id:
                    return False
            siblings = list(s.scalars(select(Policy).where(
                Policy.owner_user_id == user.id,
                Policy.insurer_name == policy.insurer_name,
                Policy.policy_number_masked == policy.policy_number_masked)))
            for p in siblings or [policy]:
                p.insured_member_id = member_id
                cov = dict(p.coverage_summary_json or {})
                cov["applicant_label"] = applicant_label
                p.coverage_summary_json = cov
            s.commit()
            return True

    # ---------------------------------------------------------------- 顧問邀請碼
    def create_agent_invite(self, line_user_id: str, valid_days: int = 7) -> Optional[dict]:
        """現有顧問產生一次性邀請碼；非顧問或 DB 未啟用回 None。"""
        if not self.enabled or not line_user_id:
            return None
        with self.Session() as s:
            agent = s.scalar(select(Agent).where(
                Agent.agent_line_user_id == line_user_id, Agent.is_active.is_(True)))
            if not agent:
                return None
            code = "INV-" + "".join(secrets.choice(
                "".join(c for c in string.ascii_uppercase + string.digits
                        if c not in "0O1IL")) for _ in range(8))
            while s.scalar(select(AgentInvite).where(AgentInvite.code == code)):
                code = "INV-" + self._gen_referral_code() + self._gen_referral_code()[:2]
            expires = _now() + timedelta(days=valid_days)
            s.add(AgentInvite(code=code, created_by=line_user_id, expires_at=expires))
            s.commit()
            return {"code": code, "expires_at": expires, "valid_days": valid_days}

    # ---------------------------------------------------------------- 隱私同意
    def has_consent(self, line_user_id: str) -> bool:
        if not self.enabled or not line_user_id:
            return False
        with self.Session() as s:
            return s.scalar(select(Consent.id).where(
                Consent.line_user_id == line_user_id)) is not None

    def record_consent(self, line_user_id: str, version: str) -> bool:
        """記錄同意（已同意則更新版本/時間）。DB 未啟用回 False。"""
        if not self.enabled or not line_user_id:
            return False
        with self.Session() as s:
            row = s.scalar(select(Consent).where(Consent.line_user_id == line_user_id))
            if row:
                row.version = version
                row.consented_at = _now()
            else:
                s.add(Consent(line_user_id=line_user_id, version=version))
            s.commit()
            return True

    # ---------------------------------------------------------------- 保障彙總
    def save_benefit_summary(self, line_user_id: str, summary) -> bool:
        if not self.enabled or not line_user_id or not summary:
            return False
        with self.Session() as s:
            row = s.get(BenefitSummaryRecord, line_user_id)
            if row:
                row.source = summary.source
                row.items_json = [i.to_dict() for i in summary.items]
                row.annual_premium_twd = summary.annual_premium_twd
                row.policy_count = summary.policy_count
                row.updated_at = _now()
            else:
                s.add(BenefitSummaryRecord(
                    line_user_id=line_user_id, source=summary.source,
                    items_json=[i.to_dict() for i in summary.items],
                    annual_premium_twd=summary.annual_premium_twd,
                    policy_count=summary.policy_count))
            s.commit()
            return True

    def get_benefit_summary(self, line_user_id: str):
        """回 BenefitSummary 或 None（DB 未啟用/無建檔）。"""
        if not self.enabled or not line_user_id:
            return None
        from app.benefit_summary import BenefitSummary
        with self.Session() as s:
            row = s.get(BenefitSummaryRecord, line_user_id)
            if not row or not row.items_json:
                return None
            return BenefitSummary.from_dict(
                {"user_id": line_user_id, "source": row.source,
                 "items": row.items_json,
                 "annual_premium_twd": row.annual_premium_twd,
                 "policy_count": row.policy_count,
                 "updated_at": row.updated_at.isoformat() if row.updated_at else ""},
                user_id=line_user_id)

    # ---------------------------------------------------------------- 刪除我的資料
    def delete_user_data(self, line_user_id: str) -> dict:
        """刪除該用戶全部 DB 資料（含顧問身分解除、客戶解綁）。回傳各類筆數。"""
        counts = {"policies": 0, "events": 0, "tags": 0, "claims": 0,
                  "household_members": 0, "consents": 0, "users": 0,
                  "agent_removed": False, "clients_unbound": 0, "invites": 0}
        if not self.enabled or not line_user_id:
            return counts
        with self.Session() as s:
            user = s.scalar(select(User).where(User.line_user_id == line_user_id))
            if user:
                # 先刪 claims（FK→policies），再 policies（FK→household_members）
                for model, key, fk in ((ClaimRequest, "claims", "user_id"),
                                       (Policy, "policies", "owner_user_id"),
                                       (HouseholdMember, "household_members", "owner_user_id"),
                                       (UserTag, "tags", "user_id"),
                                       (InteractionEvent, "events", "user_id")):
                    rows = list(s.scalars(select(model).where(
                        getattr(model, fk) == user.id)))
                    counts[key] = len(rows)
                    for r in rows:
                        s.delete(r)
                for r in s.scalars(select(RuleExecution).where(
                        RuleExecution.user_id == user.id)):
                    s.delete(r)
                s.delete(user)
                counts["users"] = 1
            for r in s.scalars(select(Consent).where(
                    Consent.line_user_id == line_user_id)):
                s.delete(r)
                counts["consents"] += 1
            agent = s.scalar(select(Agent).where(
                Agent.agent_line_user_id == line_user_id))
            if agent:
                clients = list(s.scalars(select(User).where(
                    User.assigned_agent_id == agent.id)))
                for c in clients:
                    c.assigned_agent_id = None
                counts["clients_unbound"] = len(clients)
                s.delete(agent)
                counts["agent_removed"] = True
            invites = list(s.scalars(select(AgentInvite).where(
                (AgentInvite.created_by == line_user_id)
                | (AgentInvite.used_by == line_user_id))))
            counts["invites"] = len(invites)
            for r in invites:
                s.delete(r)
            bs = s.get(BenefitSummaryRecord, line_user_id)
            if bs:
                s.delete(bs)
                counts["benefit_summaries"] = 1
            for r in s.scalars(select(PushLog).where(
                    PushLog.to_line_user_id == line_user_id)):
                s.delete(r)
            s.commit()
        logger.info("已刪除用戶資料 user=%s counts=%s", line_user_id, counts)
        return counts

    # ---------------------------------------------------------------- 推播額度
    @staticmethod
    def current_push_month(now: Optional[datetime] = None) -> str:
        """LINE 額度以 Asia/Taipei 月份計。"""
        from zoneinfo import ZoneInfo
        now = now or datetime.now(ZoneInfo("Asia/Taipei"))
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(ZoneInfo("Asia/Taipei")).strftime("%Y-%m")

    def push_usage(self, month: Optional[str] = None) -> dict:
        """本月 push 用量 {month, total, high, low}；DB 未啟用 total=None。"""
        month = month or self.current_push_month()
        if not self.enabled:
            return {"month": month, "total": None, "high": 0, "low": 0}
        with self.Session() as s:
            rows = list(s.scalars(select(PushLog.priority).where(
                PushLog.month == month)))
        return {"month": month, "total": len(rows),
                "high": rows.count("high"), "low": rows.count("low")}

    def try_reserve_push(self, priority: str, kind: str, to_line_user_id: str,
                         limit: int, low_reserve_ratio: float = 0.2) -> bool:
        """推播前檢查額度並計數。低優先（行銷喚醒）在用量達 limit*(1-保留比)
        時先停，保留額度給高優先（繳費提醒/顧問警報）；高優先達 limit 硬停。
        DB 未啟用時放行（無法計數，log 警告）。"""
        if not self.enabled:
            logger.warning("推播額度未計數（DB 未啟用）kind=%s", kind)
            return True
        month = self.current_push_month()
        with self.Session() as s:
            used = len(list(s.scalars(select(PushLog.id).where(
                PushLog.month == month))))
            if priority == "low" and used >= limit * (1 - low_reserve_ratio):
                logger.warning("推播額度保留：低優先停發 kind=%s used=%s limit=%s",
                               kind, used, limit)
                return False
            if used >= limit:
                logger.warning("推播額度已滿：停發 kind=%s priority=%s used=%s limit=%s",
                               kind, priority, used, limit)
                return False
            s.add(PushLog(month=month, priority=priority, kind=kind,
                          to_line_user_id=to_line_user_id or ""))
            s.commit()
            return True

    def record_push(self, priority: str, kind: str, to_line_user_id: str) -> None:
        """事後計數（reply 逾時改 push 等無法預檢的路徑）。"""
        if not self.enabled:
            return
        with self.Session() as s:
            s.add(PushLog(month=self.current_push_month(), priority=priority,
                          kind=kind, to_line_user_id=to_line_user_id or ""))
            s.commit()

    def stats(self) -> dict:
        if not self.enabled:
            return {"db": False}
        with self.Session() as s:
            return {"db": True,
                    "users": len(list(s.scalars(select(User.id)))),
                    "events": len(list(s.scalars(select(InteractionEvent.id))))}


db = Database()
