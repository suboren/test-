"""標準情境的理賠試算：所有數字由程式計算，AI 不得產生數字（規格第 6 節、D1）。"""
from __future__ import annotations
from dataclasses import dataclass, field
from .models import Product, ProductType


@dataclass(frozen=True)
class Scenario:
    key: str
    title: str
    hospital_days: int = 0
    surgeries: int = 0
    misc_expense: int = 0          # 自費雜費（元）
    surgery_expense: int = 0       # 每次手術自費（元）
    event: str = ""                # 重大傷病／重大疾病情境


SCENARIOS: dict[ProductType, list[Scenario]] = {
    ProductType.REIMBURSEMENT: [
        Scenario("r5", "住院 5 天、手術 1 次、自費雜費 8 萬元",
                 hospital_days=5, surgeries=1, misc_expense=80_000, surgery_expense=50_000)],
    ProductType.DAILY_HOSPITAL: [
        Scenario("d5", "住院 5 天（一般病房）", hospital_days=5),
        Scenario("d15", "住院 15 天", hospital_days=15)],
    ProductType.CRITICAL_ILLNESS_NHI: [
        Scenario("nhi", "確診並取得健保重大傷病證明", event="nhi_certificate")],
    ProductType.CRITICAL_ILLNESS_LISTED: [
        Scenario("listed", "確診條款所列的某一項疾病", event="listed_disease")],
}


@dataclass
class Line:
    text: str          # 固定模板文字（已含數字）
    amount: int        # 本行金額
    clause: str        # 條號


@dataclass
class ClaimResult:
    product_id: str
    scenario: Scenario
    total: int
    lines: list[Line]
    not_covered: list[Line]
    insufficient: bool = False

    def allowed_numbers(self) -> set[int]:
        """AI 改寫時允許出現的數字（含情境本身的數字）。"""
        s = self.scenario
        nums = {self.total, s.hospital_days, s.surgeries, s.misc_expense, s.surgery_expense}
        nums |= {l.amount for l in self.lines + self.not_covered}
        return {n for n in nums if n}


def _ref(p: Product, key: str) -> str:
    return p.clause_refs.get(key, "條款")


def calculate(p: Product, s: Scenario) -> ClaimResult:
    lines: list[Line] = []; nc: list[Line] = []
    q = p.params
    try:
        if p.type == ProductType.REIMBURSEMENT:
            misc_cap = int(q["misc_cap_per_stay"]); surg_cap = int(q["surgery_cap_per_op"])
            misc = min(s.misc_expense, misc_cap)
            lines.append(Line(f"住院雜費：上限 {misc_cap:,} 元，賠 {misc:,} 元", misc, _ref(p, "misc_cap_per_stay")))
            if s.misc_expense > misc_cap:
                nc.append(Line(f"雜費超過上限的 {s.misc_expense - misc_cap:,} 元", s.misc_expense - misc_cap,
                               _ref(p, "misc_cap_per_stay")))
            surg_total = 0
            for _ in range(s.surgeries):
                paid = min(s.surgery_expense, surg_cap); surg_total += paid
                if s.surgery_expense > surg_cap:
                    nc.append(Line(f"手術費超過上限的 {s.surgery_expense - surg_cap:,} 元",
                                   s.surgery_expense - surg_cap, _ref(p, "surgery_cap_per_op")))
            if s.surgeries:
                lines.append(Line(f"手術費：每次上限 {surg_cap:,} 元，賠 {surg_total:,} 元", surg_total,
                                  _ref(p, "surgery_cap_per_op")))
        elif p.type == ProductType.DAILY_HOSPITAL:
            per = int(q["daily_amount"]); max_days = int(q["max_days"])
            days = min(s.hospital_days, max_days); amt = per * days
            lines.append(Line(f"住院日額：每天 {per:,} 元 × {days} 天 = {amt:,} 元", amt, _ref(p, "daily_amount")))
            if s.hospital_days > max_days:
                nc.append(Line(f"超過最高給付天數的 {s.hospital_days - max_days} 天", 0, _ref(p, "max_days")))
        else:  # 重大傷病／重大疾病：一次給付
            amt = int(q["lump_sum_amount"])
            lines.append(Line(f"一次給付 {amt:,} 元", amt, _ref(p, "lump_sum_amount")))
    except (KeyError, TypeError, ValueError):
        return ClaimResult(p.product_id, s, 0, [], [], insufficient=True)
    for lim in p.key_limits:
        nc.append(Line(lim, 0, _ref(p, "key_limits")))
    return ClaimResult(p.product_id, s, sum(l.amount for l in lines), lines, nc)


DISCLAIMER_CLAIM = "⚠ 實際理賠以保險公司審核及條款為準。本範例依假設情境試算，僅供參考。"


def template_text(r: ClaimResult) -> str:
    """固定模板：AI 失敗或數字不符時使用。"""
    if r.insufficient:
        return "此商品資料不足，無法試算。"
    out = [f"【情境】{r.scenario.title}", f"【這張大概會賠】約 {r.total:,} 元"]
    out += [f"  · {l.text}（{l.clause}）" for l in r.lines]
    if r.not_covered:
        out.append("【不會賠的部分】")
        out += [f"  · {l.text}（{l.clause}）" for l in r.not_covered]
    out.append(DISCLAIMER_CLAIM)
    return "\n".join(out)
