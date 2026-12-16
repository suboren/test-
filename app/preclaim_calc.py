"""理賠預審試算：依保戶實際建檔保額計算，不拿條款段落充數。

資料來源為 DB policies / Sheets「保單明細」還原列（同一格式）：
保險公司、保單號碼（遮罩）、險種名稱、主/附約、保額/計畫別。
依情境挑相關類別，分開列實支限額、住院日額、手術定額、癌症/意外定額，
並以使用者提供的自費金額與住院天數算出估可申請金額與自付缺口。
"""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from app import plain_reply

# 追問試算額度的說法（預審流程內外都攔截，不得落入條款問答）
AMOUNT_QUESTION_RE = re.compile(
    r"(試算|可以賠|能賠|可賠|賠多少|理賠多少|賠付多少|給付多少|"
    r"額度多少|可申請多少|申請多少|理賠金額|賠多少錢|領多少)"
)

CANCER_WORDS = ("防癌", "癌症", "重大傷病", "重大疾病", "特定傷病")
ACCIDENT_WORDS = ("意外", "傷害", "骨折", "交通")
SURGERY_WORDS = ("手術", "處置")
REAL_EXPENSE_WORDS = ("實支", "雜費", "住院醫療", "醫療費用")
DAILY_WORDS = ("日額", "每日", "每天", "/日", "／日")
MEDICAL_WORDS = ("醫療", "住院", "健康", "看護", "長照")
LIFE_WORDS = ("壽險", "終身壽", "定期壽", "還本", "增額", "利率變動", "年金", "儲蓄")

NOTES = [
    "買了之後要等多久才開始賠、投保前就有的病、不賠的情況，依各保單條款。",
    "住院自費收據核銷要附收據與明細；多張保單注意收據原件或影本規定，同一筆費用不能重複領超過實際支出。",
    "手術固定金額依手術表比例給付，最高額度不等於實際領到的錢；癌症/意外固定金額要符合條款定義。",
]


def is_amount_question(text: str) -> bool:
    return bool(AMOUNT_QUESTION_RE.search(text or ""))


def _cell(row: Dict[str, Any], key: str) -> str:
    return str(row.get(key, "") or "").strip()


def mask_policy_number(raw: str) -> str:
    text = re.sub(r"[^A-Za-z0-9]", "", raw or "")
    if not text:
        return ""
    return "******" + text[-4:]


def parse_amount(raw: str) -> Optional[float]:
    """解析保額欄位數字（萬元/仟元/元）；計畫別等無數字回 None。"""
    text = str(raw or "").replace(",", "").replace("，", "")
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(億|萬|仟|千)?", text)
    if not m:
        return None
    value = float(m.group(1))
    value *= {"億": 100_000_000, "萬": 10_000, "仟": 1_000, "千": 1_000}.get(m.group(2), 1)
    return value


def fmt_money(value: float) -> str:
    if value >= 10_000 and value % 10_000 == 0:
        return f"{value / 10_000:,.0f} 萬元"
    return f"{value:,.0f} 元"


@dataclass
class CoverageItem:
    insurer: str
    plan_name: str
    policy_no: str
    amount_raw: str
    amount: Optional[float]
    kind: str  # real_expense / daily / surgery / cancer / accident / medical_fixed

    def label(self) -> str:
        kind_label = {
            "real_expense": "實支限額", "daily": "住院日額", "surgery": "手術定額上限",
            "cancer": "癌症定額", "accident": "意外定額", "medical_fixed": "醫療定額",
        }[self.kind]
        amount_text = fmt_money(self.amount) + ("/日" if self.kind == "daily" else "") \
            if self.amount is not None else f"額度未建檔（{self.amount_raw or '未標示'}）"
        no = f"（保單 {self.policy_no}）" if self.policy_no else ""
        return f"{self.insurer} {self.plan_name}{no}：{kind_label} {amount_text}"


def classify_item(plan_name: str, plan_type: str, amount_raw: str) -> Optional[str]:
    """險種 → 試算類別；壽險/儲蓄與理賠無關回 None（不列入試算）。"""
    combined = f"{plan_name} {plan_type}"
    if any(w in combined for w in CANCER_WORDS):
        return "cancer"
    if any(w in combined for w in ACCIDENT_WORDS):
        # 意外醫療實支仍屬實支類
        if any(w in combined for w in REAL_EXPENSE_WORDS):
            return "real_expense"
        return "accident"
    if any(w in combined for w in DAILY_WORDS) or any(w in amount_raw for w in DAILY_WORDS):
        return "daily"
    if any(w in combined for w in REAL_EXPENSE_WORDS):
        return "real_expense"
    if any(w in combined for w in SURGERY_WORDS):
        return "surgery"
    if any(w in combined for w in MEDICAL_WORDS):
        return "medical_fixed"
    return None  # 壽險/儲蓄/其他：不參與醫療理賠試算


def relevant_kinds(scenario: str, detail: str) -> List[str]:
    """情境 + 描述關鍵字 → 相關額度類別。"""
    text = f"{scenario} {detail}"
    kinds = ["real_expense", "daily", "surgery", "medical_fixed"]
    if "癌" in text or "重大傷病" in text:
        kinds.append("cancer")
    if any(w in text for w in ("意外", "骨折", "車禍", "跌倒", "受傷")):
        kinds.append("accident")
    if scenario.startswith("門診手術"):
        kinds = ["surgery", "real_expense", "medical_fixed"] + \
            [k for k in kinds if k in ("cancer", "accident")]
    return kinds


def extract_self_pay(detail: str) -> Optional[float]:
    """從描述抓自費金額（自費約6萬 / 自費 60,000 / 費用約5萬元）。"""
    text = (detail or "").replace(",", "").replace("，", "")
    m = re.search(r"(?:自費|費用|花費|醫療費)[^0-9]{0,4}([0-9]+(?:\.[0-9]+)?)\s*(億|萬|仟|千)?", text)
    if not m:
        return None
    value = float(m.group(1))
    value *= {"億": 100_000_000, "萬": 10_000, "仟": 1_000, "千": 1_000}.get(m.group(2), 1)
    return value


def extract_hospital_days(detail: str) -> Optional[int]:
    m = re.search(r"(?:住|住院)\s*([0-9]+)\s*(?:天|日)", detail or "")
    return int(m.group(1)) if m else None


@dataclass
class PreclaimCalc:
    scenario: str
    detail: str
    items: List[CoverageItem] = field(default_factory=list)
    all_policy_count: int = 0
    self_pay: Optional[float] = None
    days: Optional[int] = None
    lines: List[str] = field(default_factory=list)
    estimate_total: Optional[float] = None
    estimate_text: str = ""
    missing: List[str] = field(default_factory=list)

    @property
    def has_data(self) -> bool:
        return bool(self.items)


def calculate(rows: List[Dict[str, Any]], scenario: str, detail: str) -> PreclaimCalc:
    calc = PreclaimCalc(scenario=scenario or "未選情境", detail=detail or "",
                         self_pay=extract_self_pay(detail),
                         days=extract_hospital_days(detail))
    kinds = relevant_kinds(scenario, detail)
    seen = set()
    policies = set()
    for row in rows:
        plan_name = _cell(row, "險種名稱")
        if not plan_name:
            continue
        policies.add((_cell(row, "保險公司"), _cell(row, "保單號碼")))
        kind = classify_item(plan_name, _cell(row, "主/附約"), _cell(row, "保額/計畫別"))
        if kind is None or kind not in kinds:
            continue
        key = (_cell(row, "保險公司"), _cell(row, "保單號碼"), plan_name, kind)
        if key in seen:
            continue
        seen.add(key)
        calc.items.append(CoverageItem(
            insurer=_cell(row, "保險公司") or "未標明保險公司",
            plan_name=plan_name,
            policy_no=mask_policy_number(_cell(row, "保單號碼")),
            amount_raw=_cell(row, "保額/計畫別"),
            amount=parse_amount(_cell(row, "保額/計畫別")),
            kind=kind,
        ))
    calc.all_policy_count = len(policies)
    _compute(calc)
    return calc


def _sum(calc: PreclaimCalc, kind: str) -> float:
    return sum(i.amount or 0 for i in calc.items if i.kind == kind)


def _has_unknown(calc: PreclaimCalc, kind: str) -> bool:
    return any(i.kind == kind and i.amount is None for i in calc.items)


def _compute(calc: PreclaimCalc) -> None:
    if not calc.items:
        calc.missing.append("查無與此情境相關的建檔保單額度")
        calc.estimate_text = "尚無建檔額度可試算"
        return
    total = 0.0
    computable = False

    real_limit = _sum(calc, "real_expense")
    if any(i.kind == "real_expense" for i in calc.items):
        if real_limit > 0 and calc.self_pay is not None:
            got = min(calc.self_pay, real_limit)
            calc.lines.append(
                f"實支實付：自費約 {fmt_money(calc.self_pay)}、限額合計 {fmt_money(real_limit)}"
                f" → 估可申請 {fmt_money(got)}（取較小者）")
            total += got
            computable = True
        elif real_limit > 0:
            calc.lines.append(
                f"實支實付：限額合計 {fmt_money(real_limit)}，依實際收據申請，最高至限額"
                "（告訴我預估自費金額可算出確切數字）")
            calc.missing.append("預估自費金額")
        else:
            calc.lines.append("實支實付：有保單但限額未建檔（計畫別未換算金額），無法試算此項")
            calc.missing.append("實支限額（請傳保障明細照片補建檔）")

    daily = _sum(calc, "daily")
    if daily > 0:
        if calc.days:
            calc.lines.append(
                f"住院日額：{fmt_money(daily)}/日 × {calc.days} 天 = {fmt_money(daily * calc.days)}")
            total += daily * calc.days
            computable = True
        else:
            calc.lines.append(f"住院日額：{fmt_money(daily)}/日 × 住院天數（告訴我住幾天可算出）")
            calc.missing.append("住院天數")

    surgery = _sum(calc, "surgery")
    if surgery > 0:
        calc.lines.append(
            f"手術定額：上限合計 {fmt_money(surgery)}，依各保單手術表比例給付，另計（不列入下方估計）")
    elif _has_unknown(calc, "surgery"):
        calc.lines.append("手術定額：有保單但額度未建檔，無法試算此項")
        calc.missing.append("手術定額額度")

    for kind, label in (("cancer", "癌症定額"), ("accident", "意外定額"),
                        ("medical_fixed", "醫療定額")):
        amount = _sum(calc, kind)
        if amount > 0:
            if kind == "cancer":
                calc.lines.append(
                    f"{label}：{fmt_money(amount)}（符合條款定義確診時給付，列入估計）")
                total += amount
                computable = True
            else:
                calc.lines.append(
                    f"{label}：上限 {fmt_money(amount)}，依事故/給付項目認定，另計（不列入下方估計）")
        elif _has_unknown(calc, kind):
            calc.lines.append(f"{label}：有保單但額度未建檔，無法試算此項")
            calc.missing.append(f"{label}額度")

    if computable:
        calc.estimate_total = total
        calc.estimate_text = f"約 {fmt_money(total)}"
    elif real_limit > 0:
        calc.estimate_text = f"最高至實支限額 {fmt_money(real_limit)}（依實際收據）"
    else:
        calc.estimate_text = "需補齊額度資料後估算"


def format_calc_text(calc: PreclaimCalc) -> str:
    """追問試算時的完整回覆：保單清單 + 算式 + 缺口 + 注意事項。"""
    if not calc.items:
        return (
            "🧮 理賠試算需要依你實際的保單額度計算，但目前查不到與此情境相關的建檔保單。\n\n"
            "請先傳「保單首頁」或「保障明細表」照片給我建檔，或輸入「同步保單」更新資料，"
            "我就能依你的實支限額、日額、手術定額直接試算，不會用條款段落猜金額。"
        )
    lines = [f"📖 詳細說明（情境：{calc.scenario}）", "", "📋 相關保單與額度："]
    lines += [f"• {item.label()}" for item in calc.items]
    lines += ["", "🧾 試算："]
    lines += [f"• {line}" for line in calc.lines]
    lines.append(f"\n✅ 大概可申請合計：{calc.estimate_text}")
    if calc.self_pay is not None and calc.estimate_total is not None:
        gap = max(calc.self_pay - calc.estimate_total, 0)
        lines.append(
            f"💸 自己還要付：自費 {fmt_money(calc.self_pay)} − 大概可申請 "
            f"{fmt_money(calc.estimate_total)} = {fmt_money(gap)}")
    if calc.missing:
        lines.append(f"⚠️ 還缺：{'、'.join(dict.fromkeys(calc.missing))}，補上後可算得更準。")
    lines += ["", "📌 要注意："] + [f"• {n}" for n in NOTES]
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def short_calc_text(calc: PreclaimCalc) -> str:
    """第一層短結論：大概可申請多少、自己還要付多少。"""
    if not calc.items:
        return plain_reply.short_text(
            "🧮 先看結論：還不能試算\n"
            "🔴 查不到相關保單額度。\n"
            "👉 先傳保單照片建檔，或輸入「同步保單」。")
    lines = ["🧮 先看結論",
             f"✅ 大概可申請：{calc.estimate_text}"]
    if calc.self_pay is not None and calc.estimate_total is not None:
        gap = max(calc.self_pay - calc.estimate_total, 0)
        light = "🟢" if gap == 0 else "🟡" if gap <= calc.self_pay * 0.5 else "🔴"
        lines.append(f"{light} 自己還要付約 {fmt_money(gap)}"
                     f"（自費 {fmt_money(calc.self_pay)}）")
    if calc.missing:
        lines.append(f"⚠️ 還缺：{'、'.join(dict.fromkeys(calc.missing))}")
    lines.append("👇 點「看為什麼」看算法，點「看詳細說明」看保單清單。")
    return plain_reply.short_text("\n".join(lines))


def reason_calc_text(calc: PreclaimCalc) -> str:
    """第二層：算法與注意事項（不列全部保單）。"""
    if not calc.items:
        return format_calc_text(calc)
    lines = ["🤔 為什麼是這個金額", "🧾 算法："]
    lines += [f"• {line}" for line in calc.lines]
    lines.append(f"✅ 大概可申請合計：{calc.estimate_text}")
    if calc.self_pay is not None and calc.estimate_total is not None:
        gap = max(calc.self_pay - calc.estimate_total, 0)
        lines.append(f"💸 自己還要付：自費 {fmt_money(calc.self_pay)} − "
                     f"大概可申請 {fmt_money(calc.estimate_total)} = {fmt_money(gap)}")
    lines += ["", "📌 要注意："] + [f"• {n}" for n in NOTES]
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def detail_calc_text(calc: PreclaimCalc) -> str:
    """第三層：相關保單清單 + 完整算法。"""
    return format_calc_text(calc)


def coverage_prompt_text(calc: PreclaimCalc) -> str:
    """餵給 Gemini 的保戶實際額度（要求引用數字，不得捏造）。"""
    if not calc.items:
        return "（無相關建檔保單額度）"
    parts = [item.label() for item in calc.items]
    parts += calc.lines
    parts.append(f"規則試算估可申請：{calc.estimate_text}")
    return "\n".join(parts)
