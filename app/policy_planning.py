"""保單規劃：依性別、年齡、年預算、家庭狀況與已有保障做規則式規劃。

規則引擎決定優先序、建議額度與預算分配（數字不經 Gemini 改寫）；
Gemini 僅輔助產生定性說明，且 prompt 明文禁止新增/更改任何金額或比例，
失敗或未設定金鑰時用規則式說明。保費不捏造：只給預算分配金額，
實際保費依年齡/性別/體況核保後為準，需顧問試算。

隱私：問答只存記憶體 session（TTL 30 分鐘），規劃完成即清除，不寫 DB/Sheets。
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from urllib.parse import urlencode

from linebot.v3.messaging import FlexContainer, FlexMessage

from app import checkup_benchmarks as bench
from app import checkup_evidence as evidence
from app import config, plain_reply, product_catalog

logger = logging.getLogger("insurance-line-bot")

SESSION_TTL_SECONDS = 30 * 60
TRIGGERS = ("保單規劃", "規劃保單", "保險規劃", "重新規劃")
DISCLAIMER = (
    "⚠️ 這是依你的條件粗估的方向，不是保費報價。"
    "實際保費要看年齡、性別、身體狀況，投保前請顧問依條款試算。"
)
INTRO = (
    "🧭 保單規劃：點選回答 5 個問題就好。\n"
    "我會告訴你先補什麼、預算怎麼分。\n"
    "回答不保存，結束就清除；想重來輸入「重新規劃」。"
)

STEPS = [
    ("gender", "第 1 步：您的性別？（影響癌症/醫療需求與費率）",
     [("female", "👩 女", "女"), ("male", "👨 男", "男")]),
    ("age", "第 2 步：您的年齡？（可點區間，或直接輸入實際年齡，如 35）",
     [("25", "20-29 歲", "20-29歲"), ("35", "30-39 歲", "30-39歲"),
      ("45", "40-49 歲", "40-49歲"), ("55", "50-59 歲", "50-59歲"),
      ("65", "60 歲以上", "60歲以上")]),
    ("budget", "第 3 步：每年保費預算約多少？（可點區間，或直接輸入年預算金額，如 36000）",
     [("8000", "1 萬以下", "年預算1萬以下"), ("20000", "1-3 萬", "年預算1-3萬"),
      ("45000", "3-6 萬", "年預算3-6萬"), ("90000", "6-12 萬", "年預算6-12萬"),
      ("150000", "12 萬以上", "年預算12萬以上")]),
    ("family", "第 4 步：家庭狀況？（決定壽險責任額度）",
     [("single", "🧍 單身", "單身"), ("married", "💑 已婚無子女", "已婚無子女"),
      ("children", "👨‍👩‍👧 有子女", "有子女"), ("earner", "💼 主要收入者", "主要收入者")]),
    ("existing", "第 5 步：目前已有保障？（有建檔保單會自動扣缺口，可跳過）",
     [("none", "沒有", "沒有已有保障"), ("medical", "有醫療險", "有醫療險"),
      ("life", "有壽險", "有壽險"), ("both", "醫療+壽險都有", "醫療和壽險都有"),
      ("skip", "⏭️ 跳過", "跳過已有保障")]),
]
STEP_ORDER = [s[0] for s in STEPS]
FAMILY_LABELS = {"single": "單身", "married": "已婚無子女",
                 "children": "有子女", "earner": "主要收入者"}
EXISTING_LABELS = {"none": "無", "medical": "有醫療險", "life": "有壽險",
                   "both": "醫療+壽險", "skip": "未提供"}

# 規劃類別：code -> (標籤, 健診類別名, 商品類別 or None)
CATEGORIES = {
    "medical": ("醫療（住院自費收據核銷）", "醫療險", "medical"),
    "cancer": ("癌症（一次給一筆錢）", "癌症 / 重大傷病", "cancer"),
    "accident": ("意外身故/失能", "意外險", None),
    "life": ("壽險（家人生活費）", "壽險 / 儲蓄", None),
    "disability": ("失能/長照", None, None),
}


class PlanningSessionStore:
    def __init__(self, ttl_seconds: int = SESSION_TTL_SECONDS):
        self.ttl = ttl_seconds
        self._sessions: Dict[str, dict] = {}
        self._lock = threading.Lock()

    def start(self, user_key: str) -> dict:
        with self._lock:
            self._sessions[user_key] = {
                "step": STEP_ORDER[0], "answers": {},
                "expires": time.time() + self.ttl}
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


sessions = PlanningSessionStore()


def is_trigger(text: str) -> bool:
    t = text.strip()
    return t in TRIGGERS or t.startswith(("保單規劃", "規劃保單", "保險規劃"))


def _parse_amount(text: str) -> Optional[int]:
    """解析金額：支援 36000、3.6萬、3萬6、36,000。"""
    t = text.replace(",", "").replace("，", "").replace("元", "").strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*萬\s*(\d+)?", t)
    if m:
        return int(float(m.group(1)) * 10000 + int(m.group(2) or 0))
    m = re.search(r"(\d+(?:\.\d+)?)", t)
    if m:
        return int(float(m.group(1)))
    return None


def parse_answer(step: str, text: str) -> Optional[object]:
    """把使用者文字/按鈕 value 解析成該步答案；無法解析回 None。"""
    t = text.strip()
    low = t.lower()
    if step == "gender":
        if t in ("female", "女", "女性", "女生") or low == "f":
            return "female"
        if t in ("male", "男", "男性", "男生") or low == "m":
            return "male"
        return None
    if step == "age":
        band = re.search(r"(20|30|40|50)\s*[-~～]\s*(29|39|49|59)", t)
        if band:
            return int(band.group(1)) + 5
        if "60" in t and ("以上" in t or "+" in t):
            return 65
        m = re.search(r"(\d{1,3})\s*歲?", t)
        if m:
            age = int(m.group(1))
            if 0 < age <= 110:
                return age
        return None
    if step == "budget":
        ranges = [("1萬以下", 8000), ("1-3萬", 20000), ("1~3萬", 20000),
                  ("3-6萬", 45000), ("3~6萬", 45000), ("6-12萬", 90000),
                  ("6~12萬", 90000), ("12萬以上", 150000)]
        compact = t.replace(" ", "").replace("年預算", "")
        for key, val in ranges:
            if key in compact:
                return val
        amount = _parse_amount(t)
        if amount and amount >= 1000:
            return amount * 12 if "月" in t else amount
        return None
    if step == "family":
        if t in FAMILY_LABELS:
            return t
        if "主要收入" in t or "經濟支柱" in t or "養家" in t:
            return "earner"
        if "子女" in t or "小孩" in t or "孩子" in t:
            return "children"
        if "已婚" in t or "結婚" in t:
            return "married"
        if "單身" in t:
            return "single"
        return None
    if step == "existing":
        if t in EXISTING_LABELS:
            return t
        if "跳過" in t or "略過" in t:
            return "skip"
        has_med = "醫療" in t
        has_life = "壽險" in t
        if has_med and has_life:
            return "both"
        if has_med:
            return "medical"
        if has_life:
            return "life"
        if "沒有" in t or "無" in t or "都沒" in t:
            return "none"
        return None
    return None


def age_label(age: int) -> str:
    if age < 30:
        return "20-29 歲"
    if age < 40:
        return "30-39 歲"
    if age < 50:
        return "40-49 歲"
    if age < 60:
        return "50-59 歲"
    return "60 歲以上"


@dataclass
class PlanItem:
    code: str
    label: str
    priority: int
    score: float
    target: int
    existing: int
    gap: int
    allocation: int
    funded: bool
    reason: str
    products: List[dict] = field(default_factory=list)
    _pct: float = 0.0

    @property
    def allocation_pct(self) -> float:
        return self._pct


@dataclass
class Plan:
    gender: str
    age: int
    budget: int
    family: str
    existing_answer: str
    items: List[PlanItem]
    required_budget: int
    budget_ratio: float
    adequacy: str
    used_filed_policies: bool
    savings_suggested: bool
    savings_products: List[dict] = field(default_factory=list)

    @property
    def funded_items(self) -> List[PlanItem]:
        return [i for i in self.items if i.funded]

    @property
    def deferred_items(self) -> List[PlanItem]:
        return [i for i in self.items if not i.funded and i.gap > 0]


def _targets(gender: str, age: int, family: str) -> Dict[str, int]:
    medical = bench.MEDICAL_BENCHMARK[1]
    cancer = 2_000_000 if (gender == "female" or age >= 40) else 1_500_000
    accident = 2_000_000 if family in ("children", "earner") else 1_000_000
    if age >= 60:
        accident = 1_000_000
    life_base = {"single": 1_000_000, "married": 3_000_000,
                 "children": 5_000_000, "earner": 5_000_000}[family]
    if age >= 60 and family in ("single", "married"):
        life_base = 1_000_000
    targets = {"medical": medical, "cancer": cancer,
               "accident": accident, "life": life_base}
    if age >= 45:
        targets["disability"] = 1_000_000
    return targets


def _scores(gender: str, age: int, family: str) -> Dict[str, float]:
    scores = {"medical": 100.0, "cancer": 85.0, "accident": 70.0}
    if gender == "female":
        scores["cancer"] += 10
    if age >= 40:
        scores["cancer"] += 10
        scores["medical"] += 5
    scores["life"] = {"single": 45.0, "married": 75.0,
                      "children": 95.0, "earner": 98.0}[family]
    if family in ("children", "earner"):
        scores["accident"] += 10
    if age >= 60:
        scores["life"] -= 20
        scores["accident"] -= 5
    if age >= 45:
        scores["disability"] = 80.0 if age >= 55 else 55.0
    return scores


def _required_budget(age: int, family: str) -> int:
    """買足核心保障的年預算參考門檻（規劃門檻，非任何商品保費報價）。"""
    base = (24_000 if age < 30 else 36_000 if age < 40 else
            54_000 if age < 50 else 72_000 if age < 60 else 60_000)
    base += {"single": 0, "married": 12_000,
             "children": 24_000, "earner": 24_000}[family]
    return base


def _existing_amounts(existing_answer: str,
                      filed: Optional[Dict[str, float]]) -> Dict[str, int]:
    if filed:
        return {
            "medical": int(filed.get("醫療險", 0)),
            "cancer": int(filed.get("癌症 / 重大傷病", 0)),
            "accident": int(filed.get("意外險", 0)),
            "life": int(filed.get("壽險 / 儲蓄", 0)),
            "disability": 0,
        }
    amounts = {code: 0 for code in CATEGORIES}
    if existing_answer in ("medical", "both"):
        amounts["medical"] = bench.MEDICAL_BENCHMARK[0]
    if existing_answer in ("life", "both"):
        amounts["life"] = 1_000_000
    return amounts


def _reason(code: str, gender: str, age: int, family: str) -> str:
    if code == "medical":
        return "住院自費最常先發生，先把收據能賠的額度補好"
    if code == "cancer":
        extra = "女性癌症與醫療需求出現較早，" if gender == "female" else ""
        return extra + "癌症自費藥很貴，一次給一筆錢先擋治療費和沒收入的日子"
    if code == "accident":
        return "意外險保費相對低，出大事時一次給一筆錢補生活費"
    if code == "life":
        return {"single": "單身先備喪葬與債務清償額度，不必買高",
                "married": "配偶生活費需銜接，壽險額度要能撐數年支出",
                "children": "子女教育與家庭支出靠壽險銜接，額度優先拉高",
                "earner": "你是家庭收入來源，身故後家人支出全靠壽險銜接"}[family]
    return "年紀越大越可能需要長期照顧，照護費是長期支出"


def build_plan(answers: dict,
               filed_coverage: Optional[Dict[str, float]] = None) -> Plan:
    gender = answers.get("gender", "male")
    age = int(answers.get("age", 35))
    budget = int(answers.get("budget", 30000))
    family = answers.get("family", "single")
    existing_answer = answers.get("existing", "skip")
    used_filed = bool(filed_coverage) and any(
        float(v or 0) > 0 for v in filed_coverage.values())

    targets = _targets(gender, age, family)
    scores = _scores(gender, age, family)
    existing = _existing_amounts(existing_answer,
                                 filed_coverage if used_filed else None)
    required = _required_budget(age, family)
    ratio = budget / required if required else 1.0
    adequacy = ("insufficient" if ratio < 0.6 else "tight" if ratio < 1.0
                else "sufficient" if ratio < 1.5 else "ample")

    items: List[PlanItem] = []
    for code, target in targets.items():
        have = existing.get(code, 0)
        items.append(PlanItem(
            code=code, label=CATEGORIES[code][0], priority=0,
            score=scores[code], target=target, existing=have,
            gap=max(target - have, 0), allocation=0, funded=False,
            reason=_reason(code, gender, age, family)))
    items.sort(key=lambda i: (i.gap <= 0, -i.score))
    for idx, item in enumerate(items, 1):
        item.priority = idx

    gap_items = [i for i in items if i.gap > 0]
    if ratio < 0.5:
        fund_n = min(2, len(gap_items))
    elif ratio < 0.8:
        fund_n = min(3, len(gap_items))
    else:
        fund_n = len(gap_items)
    funded = gap_items[:fund_n]
    for item in funded:
        item.funded = True

    weights = {item.code: item.score * (0.5 + (item.gap / item.target if item.target else 0))
               for item in funded}
    total_w = sum(weights.values()) or 1.0
    allocated = 0
    for item in funded:
        item._pct = round(weights[item.code] / total_w * 100, 1)
        item.allocation = int(round(budget * weights[item.code] / total_w / 100) * 100)
        allocated += item.allocation
    if funded and allocated != budget:
        funded[0].allocation += budget - allocated

    for item in items:
        cat = CATEGORIES[item.code][2]
        if cat:
            item.products = product_catalog.products_by_category(cat)
        if item.code == "medical":
            item.products = item.products + product_catalog.products_by_category("surgery")

    savings = adequacy == "ample" and not [i for i in items if i.gap > 0 and not i.funded]
    return Plan(gender=gender, age=age, budget=budget, family=family,
                existing_answer=existing_answer, items=items,
                required_budget=required, budget_ratio=ratio,
                adequacy=adequacy, used_filed_policies=used_filed,
                savings_suggested=savings,
                savings_products=(product_catalog.products_by_category("usd_life")
                                  if savings else []))


def _wan(amount: float) -> str:
    return f"{amount / 10000:,.0f} 萬元" if amount >= 10000 else f"{amount:,.0f} 元"


def rule_explanation(plan: Plan) -> str:
    lines = ["📖 詳細說明（完整算法）"]
    gender_text = "女性" if plan.gender == "female" else "男性"
    lines.append(
        f"• 條件：{gender_text}、{age_label(plan.age)}（約 {plan.age} 歲）、"
        f"{FAMILY_LABELS[plan.family]}、年預算 {plan.budget:,} 元。")
    if plan.gender == "female":
        lines.append("• 性別影響：女性癌症與醫療需求出現較早，癌症一次金優先序與額度拉高。")
    if plan.age >= 50:
        lines.append("• 年齡影響：50 歲後醫療/癌症費率明顯上升、核保變嚴，"
                     "先把醫療與癌症買足，並加入失能/長照。")
    elif plan.age < 30:
        lines.append("• 年齡影響：年輕費率低，先用低保費把醫療、癌症、意外額度買足，"
                     "壽險依家庭責任再加。")
    else:
        lines.append("• 年齡影響：費率隨年齡上升，醫療與癌症不要拖，越晚買越貴。")
    if plan.used_filed_policies:
        lines.append("• 已依你建檔保單的實際額度扣掉已有保障，只規劃缺口部分。")
    elif plan.existing_answer not in ("skip", "none"):
        lines.append("• 已有保障依你的回答推估（有醫療/壽險視為達基準下限），"
                     "傳保單照片建檔後可改用實際額度重算。")

    if plan.adequacy == "insufficient":
        lines.append(
            f"• 預算夠不夠：年預算 {plan.budget:,} 元，低於大概需要的年預算 "
            f"{plan.required_budget:,} 元（約 {plan.budget_ratio * 100:.0f}%），"
            "不足以一次買足。先集中做前 "
            f"{len(plan.funded_items)} 項，其餘缺口明列如下，不要假裝已買足：")
    elif plan.adequacy == "tight":
        lines.append(
            f"• 預算夠不夠：年預算 {plan.budget:,} 元，接近大概需要的年預算 "
            f"{plan.required_budget:,} 元（約 {plan.budget_ratio * 100:.0f}%），"
            "先買到至少要有的額度，比較安心的額度之後再補。")
    elif plan.adequacy == "sufficient":
        lines.append(
            f"• 預算夠不夠：年預算 {plan.budget:,} 元，達到大概需要的年預算 "
            f"{plan.required_budget:,} 元，核心保障可一次規劃到位。")
    else:
        lines.append(
            f"• 預算夠不夠：年預算 {plan.budget:,} 元，高於大概需要的年預算 "
            f"{plan.required_budget:,} 元（約 {plan.budget_ratio * 100:.0f}%），"
            "保障買足後有餘，再考慮進階選項。")

    for item in plan.items:
        if item.gap <= 0:
            lines.append(f"• {item.label}：已有 {_wan(item.existing)}，"
                         f"達建議 {_wan(item.target)}，本期不需再買。")
        elif item.funded:
            lines.append(
                f"• 優先 {item.priority} {item.label}：建議 {_wan(item.target)}"
                f"（已有 {_wan(item.existing)}，還缺 {_wan(item.gap)}），"
                f"分配年預算 {item.allocation:,} 元（{item.allocation_pct:.0f}%）。"
                f"{item.reason}。")
        else:
            lines.append(
                f"• 延後 {item.label}：建議 {_wan(item.target)}"
                f"（已有 {_wan(item.existing)}，還缺 {_wan(item.gap)}），"
                "本期預算先不做，下一階段補。")
        cat_name = CATEGORIES[item.code][1]
        if cat_name and item.gap > 0:
            lines += evidence.evidence_lines(cat_name)[:1]
            lines.append(evidence.gap_formula_line(
                cat_name, item.existing, (item.target, item.target)))

    if plan.savings_suggested:
        lines.append("• 進階選項：核心保障已規劃到位且預算有餘，可再評估美金儲蓄壽險"
                     "做長期累積；儲蓄險不能取代醫療/癌症保障，順序不要顛倒。")
    lines.append("• 保費提醒：以上是預算分配，不是保費報價；實際保費依年齡、性別、"
                 "體況與核保為準，請點「找顧問試算」由顧問依條款試算。")
    lines.append(DISCLAIMER)
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def short_explanation(plan: Plan, ai_sentence: str = "") -> str:
    """第一層白話短結論：缺什麼、補多少、預算怎麼分（每點一行）。"""
    lines = ["🧭 先看結論"]
    funded = plan.funded_items
    if funded:
        first = funded[0]
        lines.append(
            f"{plain_reply.category_icon(first.code)} 先補{first.label}："
            f"還差 {plain_reply.money_wan(first.gap)}，"
            f"每年先分 {first.allocation:,} 元。")
        rest = funded[1:3]
        for item in rest:
            lines.append(
                f"{plain_reply.category_icon(item.code)} 再補{item.label}："
                f"還差 {plain_reply.money_wan(item.gap)}，"
                f"每年分 {item.allocation:,} 元。")
    else:
        lines.append("🟢 主要保障都夠了，這次不用再加買。")
    if plan.deferred_items:
        names = "、".join(i.label for i in plan.deferred_items[:2])
        lines.append(f"⏭️ 預算先不夠，{names}之後再補。")
    if ai_sentence:
        lines.append("💬 " + ai_sentence.strip().lstrip("•・- "))
    lines.append("👇 點「看為什麼」看原因，點「看詳細說明」看完整算法。")
    return plain_reply.short_text("\n".join(lines))


def reason_explanation(plan: Plan) -> str:
    """第二層：為什麼這樣分（白話原因 + 數字依據，不重複短結論）。"""
    lines = ["🤔 為什麼這樣分"]
    gender_text = "女性" if plan.gender == "female" else "男性"
    lines.append(f"👤 你的條件：{gender_text}、{age_label(plan.age)}、"
                 f"{FAMILY_LABELS[plan.family]}、年預算 {plan.budget:,} 元。")
    if plan.gender == "female":
        lines.append("🎗️ 女性癌症和醫療需求常比較早出現，癌症先拉高。")
    if plan.age >= 50:
        lines.append("🏥 50 歲後保費變貴、也比較難買，醫療和癌症先買好。")
    elif plan.age < 30:
        lines.append("🌱 年輕時保費便宜，先把醫療、癌症、意外買夠。")
    else:
        lines.append("⏰ 保費會隨年齡變貴，醫療和癌症不要拖。")
    if plan.used_filed_policies:
        lines.append("📋 已扣掉你建檔保單的實際額度，只看還缺的部分。")
    for item in plan.items:
        if item.gap > 0:
            light, label, _ = plain_reply.status_light(
                item.existing / item.target if item.target else 0)
            lines.append(f"{light} {item.label}：{label}。{item.reason}。")
            cat_name = CATEGORIES[item.code][1]
            if cat_name:
                lines += evidence.evidence_lines(cat_name)[:1]
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def detail_explanation(plan: Plan) -> str:
    """第三層：完整算法與數字依據（點選才展開）。"""
    return rule_explanation(plan)


def explain_with_ai(plan: Plan) -> str:
    """第一層短結論：規則數字為準，Gemini 只補一句白話總結。

    不再同時送 Gemini 長文 + 規則長文（使用者截圖的重複問題）；
    完整算法改點「看詳細說明」展開。
    """
    if not config.gemini_configured():
        return short_explanation(plan)
    summary = "; ".join(
        f"{i.label}建議{_wan(i.target)}缺{_wan(i.gap)}分配{i.allocation}元"
        for i in plan.items)
    prompt = (
        "你是保險規劃說明助理。以下規劃數字已由規則引擎決定，"
        "你只能用繁體中文白話補一句總結（為什麼先補這些），"
        "嚴禁新增、更改或重述任何金額、額度、比例數字，嚴禁推薦特定商品購買，"
        "不要用術語（風險轉嫁、配置、門檻、基準下限）。\n"
        f"條件：性別{plan.gender}、年齡{plan.age}、家庭{plan.family}、"
        f"預算夠不夠{plan.adequacy}。規劃摘要（勿重述數字）：{summary}\n"
        "只輸出 1 句話，45 字以內。")
    try:
        response = config.generate_content(prompt)
        text = (getattr(response, "text", "") or "").strip()
        sentence = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        sentence = re.split(r"(?<=[。！？])", sentence)[0].strip()
        if sentence:
            return short_explanation(plan, plain_reply.plainify(sentence)[:60])
    except Exception:
        logger.exception("規劃 Gemini 說明失敗，改用規則短結論")
    return short_explanation(plan)


def _text(t: str, **kw) -> dict:
    node = {"type": "text", "text": t, "wrap": True}
    node.update(kw)
    return node


def _button(label: str, data: str, display: str, primary: bool = False) -> dict:
    return {"type": "button", "style": "primary" if primary else "secondary",
            "height": "sm",
            "action": {"type": "postback", "label": label[:40], "data": data,
                       "displayText": display[:300]}}


def _flex(alt: str, bubble: dict) -> FlexMessage:
    return FlexMessage(alt_text=alt, contents=FlexContainer.from_dict(bubble))


def build_step_card(step: str) -> FlexMessage:
    _, question, options = next(s for s in STEPS if s[0] == step)
    buttons = [
        _button(label, urlencode({"action": "plan_answer", "step": step,
                                  "value": value}), display)
        for value, label, display in options
    ]
    return _flex("保單規劃", {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical",
                   "backgroundColor": "#1B4F72", "paddingAll": "16px",
                   "contents": [_text("🧭 保單規劃", color="#FFFFFF",
                                      weight="bold", size="md"),
                                _text(question, color="#D6EAF8", size="sm",
                                      margin="xs")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "14px", "contents": buttons},
        "footer": {"type": "box", "layout": "vertical", "paddingAll": "10px",
                   "contents": [_text("也可直接打字回答；輸入「重新規劃」可重來",
                                      size="xxs", color="#888888",
                                      align="center")]},
    })


def _bar(pct: float) -> dict:
    width = max(min(pct, 100), 2)
    return {"type": "box", "layout": "horizontal", "height": "8px",
            "backgroundColor": "#EAEDED", "cornerRadius": "4px",
            "contents": [{"type": "box", "layout": "vertical",
                          "width": f"{width:.0f}%", "height": "8px",
                          "backgroundColor": "#2E86C1", "cornerRadius": "4px",
                          "contents": []}]}


ADEQUACY_LABELS = {
    "insufficient": "🔴 不夠，先補最重要的",
    "tight": "🟡 差一點，先買至少要有的",
    "sufficient": "🟢 夠了，可以一次買好",
    "ample": "🟢 很夠，還可以再加選項",
}


def build_plan_card(plan: Plan) -> FlexMessage:
    gender_text = "女性" if plan.gender == "female" else "男性"
    body: List[dict] = [
        _text(f"{gender_text}・{age_label(plan.age)}・{FAMILY_LABELS[plan.family]}"
              f"・年預算 {plan.budget:,} 元", size="sm", weight="bold"),
        _text(f"預算夠不夠：{ADEQUACY_LABELS[plan.adequacy]}",
              size="md", weight="bold", color="#1B4F72"),
        _text(f"大概需要的年預算 {plan.required_budget:,} 元（不是保費報價）",
              size="xs", color="#555555"),
        {"type": "separator", "margin": "md"},
    ]
    for item in plan.items:
        icon = plain_reply.category_icon(item.code)
        if item.gap <= 0:
            body.append(_text(
                f"🟢 {icon} {item.label}：夠了（已有 {plain_reply.money_wan(item.existing)}）",
                size="sm", weight="bold", margin="sm"))
            continue
        light, light_label, _ = plain_reply.status_light(
            item.existing / item.target if item.target else 0)
        status = (f"每年先分 {item.allocation:,} 元（佔預算 {item.allocation_pct:.0f}%）"
                  if item.funded else "⏭️ 預算先不夠，之後再補")
        body.append(_text(
            f"{light} {icon} 先補順序 {item.priority}｜{item.label}：{light_label}",
            size="sm", weight="bold", margin="sm"))
        body.append(_text(
            f"還差 {plain_reply.money_wan(item.gap)}"
            f"（已有 {plain_reply.money_wan(item.existing)}，"
            f"建議 {plain_reply.money_wan(item.target)}）",
            size="lg", weight="bold", color="#C0392B"))
        if item.funded:
            body.append(_bar(item.allocation_pct))
        body.append(_text(status, size="sm", color="#555555"))
        for product in item.products[:2]:
            body.append(_button(
                f"看特色：{product['insurer']}{product['name'][:12]}",
                urlencode({"action": "product_detail",
                           "id": product["product_id"]}),
                f"查商品 {product['name']}"))
        if not item.products:
            body.append(_text("（這類還沒有商品資料，請顧問幫你試算）",
                              size="xxs", color="#888888"))
    if plan.savings_suggested:
        body.append({"type": "separator", "margin": "md"})
        body.append(_text("💵 進階選項：保障到位且預算有餘，可評估美金儲蓄壽險"
                          "（不能取代保障）", size="sm", weight="bold"))
        for product in plan.savings_products[:2]:
            body.append(_button(
                f"看特色：{product['insurer']}{product['name'][:12]}",
                urlencode({"action": "product_detail",
                           "id": product["product_id"]}),
                f"查商品 {product['name']}"))
    footer = plain_reply.detail_buttons("planning") + [
        _button("👨‍💼 找顧問試算", "action=contact_advisor",
                "我想預約專人進行保單健診", primary=True),
        _button("🔍 商品比較", urlencode({"action": "product_compare",
                                          "cat": "medical"}), "比較醫療險"),
        _button("🔄 重新規劃", "action=start_planning", "重新規劃"),
    ]
    return _flex("保單規劃結果", {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical",
                   "backgroundColor": "#1B4F72", "paddingAll": "16px",
                   "contents": [_text("🧭 保單規劃結果", color="#FFFFFF",
                                      weight="bold", size="md"),
                                _text("先補什麼・還差多少・預算怎麼分",
                                      color="#D6EAF8", size="xs", margin="xs")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "14px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": footer},
    })
