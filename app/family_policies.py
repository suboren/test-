"""家庭保單關係網（B2C 留存）：一人管理全家保單。

成員存 DB household_members（關係、姓名、生日、是否主要收入者），
保單以 policies.insured_member_id 歸戶到被保險人，要保人標記存
coverage_summary_json.applicant_label。檢查「要保人 ≠ 被保險人」
風險：父母幫小孩買、配偶互保時，要保人身故/失能可能造成保費
無人繳、保單停效或成為遺產問題，建議加保要保人豁免保費附約。

全家保障總覽沿用健診 benchmarks/evidence 口徑給缺口判斷。
刪除我的資料時 household_members 一併清除（db.delete_user_data）。
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from linebot.v3.messaging import FlexContainer, FlexMessage

from app import checkup_benchmarks as bench
from app import plain_reply
from app.policy_sync import parse_amount, parse_date
from app.preclaim_calc import fmt_money, mask_policy_number

logger = logging.getLogger("insurance-line-bot")

TRIGGERS = ("家庭保單", "全家保單", "家庭保障", "家人保單")
ADD_TRIGGERS = ("新增家人", "新增家庭成員", "加入家人")
ASSIGN_TRIGGERS = ("指定保單歸戶", "保單歸戶", "歸戶保單")
RELATIONS = ("本人", "配偶", "子女", "兒子", "女兒", "父親", "母親", "父母", "兄弟姊妹", "其他")
CHILD_RELATIONS = ("子女", "兒子", "女兒")
DISCLAIMER = (
    "⚠️ 家庭保障總覽依建檔資料與一般參考基準試算，僅供規劃討論，"
    "不構成投保建議；豁免附約有投保年齡、體況與主約限制，"
    "實際以各保險公司條款與核保為準，調整前請由顧問逐張核對。"
)
INTRO = (
    "👨‍👩‍👧 家庭保單關係網：一人管理全家保單。\n"
    "• 新增家人：輸入「新增家人 關係 姓名 生日」"
    "（例：新增家人 配偶 小美 1990-05-01；主要收入者加註「主要收入者」）\n"
    "• 指定保單歸戶：把建檔保單指定被保險人與要保人\n"
    "• 家庭保單：看全家保障總覽與豁免缺口檢查"
)
ADD_PROMPT = (
    "請輸入：新增家人 關係 姓名 生日\n"
    "例：新增家人 子女 小明 2018-03-02\n"
    "主要收入者請在最後加「主要收入者」，例：新增家人 配偶 小美 1990-05-01 主要收入者\n"
    "關係可填：配偶/子女/父親/母親/兄弟姊妹/其他。生日可用西元或民國年。"
)

# DB product_category -> 總覽類別
CATEGORY_LABELS = {
    "medical": "醫療險", "cancer": "癌症 / 重大傷病",
    "accident": "意外險", "life": "壽險 / 儲蓄", "savings": "壽險 / 儲蓄",
    "disability_ltc": "失能/長照",
}
OVERVIEW_CATEGORIES = ["醫療險", "癌症 / 重大傷病", "意外險", "壽險 / 儲蓄"]


def is_trigger(text: str) -> bool:
    return (text or "").strip() in TRIGGERS


def is_add_trigger(text: str) -> bool:
    t = (text or "").strip()
    return t in ADD_TRIGGERS or t.startswith(("新增家人", "新增家庭成員"))


def is_assign_trigger(text: str) -> bool:
    return (text or "").strip() in ASSIGN_TRIGGERS


@dataclass
class MemberInput:
    relation: str
    name: str
    birth_date: date
    is_primary_earner: bool = False


def parse_member_input(text: str) -> Optional[MemberInput]:
    """解析「新增家人 配偶 小美 1990-05-01 主要收入者」。"""
    t = (text or "").strip()
    for prefix in ("新增家人", "新增家庭成員", "加入家人"):
        if t.startswith(prefix):
            t = t[len(prefix):].strip(" ：:")
            break
    is_earner = "主要收入者" in t or "主要經濟來源" in t
    t = t.replace("主要收入者", "").replace("主要經濟來源", "").strip()
    birth = parse_date(t)
    if birth is None:
        return None
    # 移除日期片段後，剩下「關係 姓名」
    t_wo_date = re.sub(r"\d{2,4}[-/年]\d{1,2}[-/月]\d{1,2}日?", "", t).strip()
    parts = [p for p in re.split(r"[\s,，、]+", t_wo_date) if p]
    if len(parts) < 2:
        return None
    relation, name = parts[0], "".join(parts[1:])
    if relation not in RELATIONS or not name:
        return None
    return MemberInput(relation=relation, name=name, birth_date=birth,
                       is_primary_earner=is_earner)


def age_of(birth_date: Optional[date], today: Optional[date] = None) -> Optional[int]:
    if not birth_date:
        return None
    today = today or date.today()
    years = today.year - birth_date.year
    if (today.month, today.day) < (birth_date.month, birth_date.day):
        years -= 1
    return years


def member_label(member: Dict[str, Any]) -> str:
    age = age_of(member.get("birth_date"))
    age_text = f"，{age} 歲" if age is not None else ""
    earner = "，主要收入者" if member.get("is_primary_earner") else ""
    return f"{member.get('relation', '')} {member.get('name', '')}{age_text}{earner}"


# ---------------------------------------------------------------- 總覽/缺口
@dataclass
class PersonOverview:
    member_id: Optional[str]
    label: str
    relation: str
    is_primary_earner: bool = False
    age: Optional[int] = None
    coverage: Dict[str, float] = field(default_factory=dict)
    policy_count: int = 0
    gaps: List[str] = field(default_factory=list)


def _policy_coverage(policy: Dict[str, Any]) -> Optional[float]:
    cov = policy.get("coverage_summary_json") or {}
    raw = str(cov.get("sum_insured") or "")
    if any(m in raw for m in ("計畫", "日額", "每日", "/日", "單位", "型")):
        return None
    amount, _ = parse_amount(raw)
    return amount


def _gap_lines(person: PersonOverview) -> List[str]:
    gaps = []
    medical = person.coverage.get("醫療險", 0)
    if medical < bench.MEDICAL_BENCHMARK[0]:
        gaps.append(f"醫療險 {fmt_money(medical)}，{bench.verdict(medical, bench.MEDICAL_BENCHMARK)}"
                    f"（缺口約 {fmt_money(bench.MEDICAL_BENCHMARK[0] - medical)}）")
    cancer = person.coverage.get("癌症 / 重大傷病", 0)
    if person.relation not in CHILD_RELATIONS and cancer < bench.CANCER_BENCHMARK[0]:
        gaps.append(f"癌症 {fmt_money(cancer)}，{bench.verdict(cancer, bench.CANCER_BENCHMARK)}"
                    f"（缺口約 {fmt_money(bench.CANCER_BENCHMARK[0] - cancer)}）")
    accident = person.coverage.get("意外險", 0)
    if accident < bench.ACCIDENT_BENCHMARK[0]:
        gaps.append(f"意外險 {fmt_money(accident)}，{bench.verdict(accident, bench.ACCIDENT_BENCHMARK)}"
                    f"（缺口約 {fmt_money(bench.ACCIDENT_BENCHMARK[0] - accident)}）")
    life = person.coverage.get("壽險 / 儲蓄", 0)
    if person.is_primary_earner and life < 3_000_000:
        gaps.append(f"壽險 {fmt_money(life)}，主要收入者家庭責任保障偏低"
                    f"（以 300 萬下限計缺口約 {fmt_money(3_000_000 - life)}）")
    elif person.relation in CHILD_RELATIONS:
        pass  # 子女壽險非優先，不列缺口
    elif life <= 0 and person.relation != "本人":
        gaps.append("壽險無紀錄，家庭責任保障是缺口")
    return gaps


def build_overview(members: List[Dict[str, Any]],
                   policies: List[Dict[str, Any]]) -> List[PersonOverview]:
    """本人 + 各成員的保障總覽；未歸戶保單算本人。"""
    persons: Dict[Optional[str], PersonOverview] = {
        None: PersonOverview(member_id=None, label="本人", relation="本人"),
    }
    for m in members:
        persons[m["id"]] = PersonOverview(
            member_id=m["id"], label=member_label(m), relation=m.get("relation", ""),
            is_primary_earner=bool(m.get("is_primary_earner")),
            age=age_of(m.get("birth_date")))
    seen_policies = set()
    for p in policies:
        person = persons.get(p.get("insured_member_id")) or persons[None]
        key = (p.get("insurer_name"), p.get("policy_number_masked"))
        if key not in seen_policies:
            seen_policies.add(key)
            person.policy_count += 1
        category = CATEGORY_LABELS.get(p.get("product_category") or "")
        amount = _policy_coverage(p)
        if category and amount:
            person.coverage[category] = person.coverage.get(category, 0) + amount
    for person in persons.values():
        person.gaps = _gap_lines(person)
    return list(persons.values())


# ---------------------------------------------------------------- 豁免檢查
@dataclass
class WaiverRisk:
    insurer: str
    product_name: str
    policy_no: str
    insured_label: str
    applicant_label: str
    reason: str


def waiver_risks(members: List[Dict[str, Any]],
                 policies: List[Dict[str, Any]]) -> List[WaiverRisk]:
    """要保人 ≠ 被保險人且同保單無豁免附約 → 風險清單。"""
    member_by_id = {m["id"]: m for m in members}
    waiver_policies = {
        (p.get("insurer_name"), p.get("policy_number_masked"))
        for p in policies if "豁免" in (p.get("product_name") or "")
    }
    risks: List[WaiverRisk] = []
    seen = set()
    for p in policies:
        member = member_by_id.get(p.get("insured_member_id"))
        if not member or member.get("relation") == "本人":
            continue
        cov = p.get("coverage_summary_json") or {}
        applicant = str(cov.get("applicant_label") or "本人").strip()
        insured_label = member_label(member)
        # 要保人就是被保險人本人 → 無此風險
        if applicant in (member.get("name"), insured_label):
            continue
        key = (p.get("insurer_name"), p.get("policy_number_masked"),
               p.get("product_name"))
        if key in seen:
            continue
        seen.add(key)
        if (p.get("insurer_name"), p.get("policy_number_masked")) in waiver_policies:
            continue
        if member.get("relation") in CHILD_RELATIONS:
            reason = ("父母幫子女投保：要保人（父母）身故/失能時，保費可能無人繳納"
                      "導致停效，保單也可能成為遺產需辦理繼承/變更要保人，"
                      "子女保障中斷風險高。")
        elif member.get("relation") == "配偶":
            reason = ("配偶互保：要保人身故/失能時，被保險人可能同時面臨收入中斷"
                      "與保費繳納問題，保單停效風險高。")
        else:
            reason = ("要保人與被保險人不同人：要保人身故/失能時，"
                      "保費繳納與保單權利行使都可能出問題。")
        risks.append(WaiverRisk(
            insurer=p.get("insurer_name") or "未標明保險公司",
            product_name=p.get("product_name") or "",
            policy_no=mask_policy_number(p.get("policy_number_masked") or ""),
            insured_label=insured_label,
            applicant_label=applicant,
            reason=reason,
        ))
    return risks


def format_overview_text(members: List[Dict[str, Any]],
                         policies: List[Dict[str, Any]]) -> str:
    persons = build_overview(members, policies)
    risks = waiver_risks(members, policies)
    lines = ["👨‍👩‍👧 全家保障總覽", ""]
    if not members:
        lines.append("尚未新增家庭成員。輸入「新增家人 配偶 小美 1990-05-01」開始建立，"
                     "再用「指定保單歸戶」把保單指定被保險人。")
        lines.append("")
    for person in persons:
        lines.append(f"🧑 {person.label}（{person.policy_count} 張保單）")
        for category in OVERVIEW_CATEGORIES:
            amount = person.coverage.get(category, 0)
            lines.append(f"• {category}：{fmt_money(amount) if amount else '無固定保額紀錄'}")
        if person.gaps:
            lines.append("  ⚠️ 缺口：" + "；".join(person.gaps))
        else:
            lines.append("  ✅ 主要保障都達到至少要有的額度")
        lines.append("")
    if risks:
        lines.append("🛡️ 要保人豁免缺口檢查（要保人 ≠ 被保險人）：")
        for risk in risks:
            no = f"（保單 {risk.policy_no}）" if risk.policy_no else ""
            lines.append(f"• {risk.insurer} {risk.product_name}{no}："
                         f"被保險人 {risk.insured_label}、要保人 {risk.applicant_label}")
            lines.append(f"  └ {risk.reason}")
            lines.append("  └ 建議：加保「要保人豁免保費附約」（要保人身故/失能時"
                         "豁免後續保費、保障繼續），並檢視受益人與繼任要保人安排。")
    elif members:
        lines.append("🛡️ 要保人豁免檢查：未發現要保人≠被保險人且無豁免附約的保單。")
    lines += ["", bench.BENCHMARK_TEXT, "", DISCLAIMER]
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def short_overview_text(members: List[Dict[str, Any]],
                        policies: List[Dict[str, Any]]) -> str:
    """第一層短結論：誰缺什麼、豁免風險幾張。"""
    persons = build_overview(members, policies)
    risks = waiver_risks(members, policies)
    lines = ["👨‍👩‍👧 先看結論"]
    if not members:
        lines.append("📋 還沒新增家人，先點「新增家人」。")
    for person in persons[:4]:
        if person.gaps:
            lines.append(f"🟡 {person.label}：有 {len(person.gaps)} 項保障偏少。")
        else:
            lines.append(f"🟢 {person.label}：主要保障都夠了。")
    if risks:
        lines.append(f"🔴 有 {len(risks)} 張保單要注意：繳費的人出事，"
                     "保單可能停掉。")
        lines.append("👉 考慮加「繳費的人出事不用再繳費」的保障。")
    elif members:
        lines.append("🟢 沒發現繳費的人不同、又沒加保護的保單。")
    lines.append("👇 點「看詳細說明」看每個人金額。")
    return plain_reply.short_text("\n".join(lines), max_lines=7)


def detail_overview_text(members: List[Dict[str, Any]],
                         policies: List[Dict[str, Any]]) -> str:
    return format_overview_text(members, policies)


# ---------------------------------------------------------------- 歸戶 session
class FamilySessionStore:
    """歸戶/新增家人流程狀態（記憶體、TTL 30 分鐘）。"""

    def __init__(self, ttl_seconds: int = 30 * 60):
        self.ttl = ttl_seconds
        self._sessions: Dict[str, dict] = {}
        self._lock = threading.Lock()

    def start(self, user_key: str, state: str, **kw) -> dict:
        with self._lock:
            self._sessions[user_key] = {"state": state,
                                        "expires": time.time() + self.ttl, **kw}
            return self._sessions[user_key]

    def get(self, user_key: str) -> Optional[dict]:
        with self._lock:
            s = self._sessions.get(user_key)
            if not s or s["expires"] <= time.time():
                self._sessions.pop(user_key, None)
                return None
            return s

    def update(self, user_key: str, **kw) -> None:
        with self._lock:
            s = self._sessions.get(user_key)
            if s:
                s.update(kw)
                s["expires"] = time.time() + self.ttl

    def clear(self, user_key: str) -> None:
        with self._lock:
            self._sessions.pop(user_key, None)


sessions = FamilySessionStore()


# ---------------------------------------------------------------- Flex 卡片
def _flex(alt: str, bubble: dict) -> FlexMessage:
    return FlexMessage(alt_text=alt, contents=FlexContainer.from_dict(bubble))


def _postback_button(label: str, action: str, display: str,
                     primary: bool = False, **params) -> dict:
    btn = {"type": "button", "style": "primary" if primary else "secondary",
           "height": "sm",
           "action": {"type": "postback", "label": label[:40],
                      "data": urlencode({"action": action, **params}),
                      "displayText": display}}
    if primary:
        btn["color"] = "#2F855A"
    return btn


def _message_button(label: str, text: str) -> dict:
    return {"type": "button", "style": "secondary", "height": "sm",
            "action": {"type": "message", "label": label[:40], "text": text}}


def build_family_card(members: List[Dict[str, Any]],
                      policies: List[Dict[str, Any]]) -> FlexMessage:
    persons = build_overview(members, policies)
    risks = waiver_risks(members, policies)
    body = []
    for person in persons:
        cov_text = "、".join(
            f"{c.replace(' / 重大傷病', '').replace(' / 儲蓄', '')} "
            f"{fmt_money(person.coverage.get(c, 0)) if person.coverage.get(c) else '無'}"
            for c in OVERVIEW_CATEGORIES)
        body.append({"type": "text", "wrap": True, "size": "sm", "weight": "bold",
                     "margin": "md", "text": f"🧑 {person.label}"})
        body.append({"type": "text", "wrap": True, "size": "xs", "text": cov_text})
        if person.gaps:
            body.append({"type": "text", "wrap": True, "size": "xs",
                         "color": "#9B2C2C",
                         "text": f"🟡 有 {len(person.gaps)} 項保障偏少（點看詳細說明）"})
    if risks:
        body.append({"type": "text", "wrap": True, "size": "sm", "weight": "bold",
                     "color": "#9B2C2C", "margin": "md",
                     "text": f"🔴 {len(risks)} 張保單要注意：繳費的人出事，保單可能停掉"})
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#285E61",
                   "paddingAll": "16px", "contents": [
                       {"type": "text", "text": "👨‍👩‍👧 家庭保單關係網",
                        "color": "#FFFFFF", "weight": "bold", "size": "lg"}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body or [
                     {"type": "text", "wrap": True, "size": "sm",
                      "text": "尚未新增家庭成員。"}]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents":
                       plain_reply.detail_buttons("family", has_reason=False) + [
                       _message_button("➕ 新增家人", "新增家人"),
                       _postback_button("🗂️ 指定保單歸戶", "family_assign_start",
                                        "指定保單歸戶", primary=True),
                       _message_button("📊 保單健診", "保單健診"),
                   ]},
    }
    return _flex("家庭保單總覽", bubble)


def build_assign_policy_card(policies: List[Dict[str, Any]]) -> FlexMessage:
    """歸戶第 1 步：選保單（以清單索引傳遞，避免 postback 過長）。"""
    body = [{"type": "text", "wrap": True, "size": "sm",
             "text": "指定保單歸戶：先點選要歸戶的保單（同保單多項保障會一起指定）。"}]
    seen = set()
    for idx, p in enumerate(policies):
        key = (p.get("insurer_name"), p.get("policy_number_masked"))
        if key in seen:
            continue
        seen.add(key)
        no = mask_policy_number(p.get("policy_number_masked") or "")
        label = f"{p.get('insurer_name', '')} {p.get('product_name', '')}"
        if no:
            label += f"（{no}）"
        body.append(_postback_button(label, "family_assign_policy", label, idx=idx))
        if len(body) > 11:
            body.append({"type": "text", "wrap": True, "size": "xs",
                         "color": "#888888", "text": "（僅顯示前 10 張，其餘請先完成這批再繼續）"})
            break
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#285E61",
                   "paddingAll": "16px", "contents": [
                       {"type": "text", "text": "🗂️ 指定保單歸戶（1/3 選保單）",
                        "color": "#FFFFFF", "weight": "bold", "size": "md", "wrap": True}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
    }
    return _flex("指定保單歸戶", bubble)


def build_assign_member_card(members: List[Dict[str, Any]]) -> FlexMessage:
    body = [{"type": "text", "wrap": True, "size": "sm",
             "text": "這張保單的被保險人是誰？"}]
    body.append(_postback_button("🧑 本人", "family_assign_member", "被保險人：本人",
                                 member_id="self"))
    for m in members:
        body.append(_postback_button(f"🧑 {member_label(m)}", "family_assign_member",
                                     f"被保險人：{member_label(m)}",
                                     member_id=m["id"]))
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#285E61",
                   "paddingAll": "16px", "contents": [
                       {"type": "text", "text": "🗂️ 指定保單歸戶（2/3 選被保險人）",
                        "color": "#FFFFFF", "weight": "bold", "size": "md", "wrap": True}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
    }
    return _flex("選擇被保險人", bubble)


def build_assign_applicant_card() -> FlexMessage:
    body = [{"type": "text", "wrap": True, "size": "sm",
             "text": "這張保單的要保人（繳費與行使權利的人）是誰？"
                     "要保人與被保險人不同人時，我會檢查豁免附約缺口。"}]
    for who, label in (("self", "🧑 本人"), ("insured", "🧑 被保險人本人"),
                       ("parent", "👴 父母"), ("spouse", "💑 配偶"),
                       ("other", "其他家人")):
        body.append(_postback_button(label, "family_assign_applicant",
                                     f"要保人：{label}", who=who))
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#285E61",
                   "paddingAll": "16px", "contents": [
                       {"type": "text", "text": "🗂️ 指定保單歸戶（3/3 選要保人）",
                        "color": "#FFFFFF", "weight": "bold", "size": "md", "wrap": True}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
    }
    return _flex("選擇要保人", bubble)
