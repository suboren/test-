"""保單健診數據佐證：說明「為什麼缺少的額度是這個數字」。

每條證據標明來源：官方統計（衛福部/主計總處）寫名稱與年份；
查不到可靠官方統計的費用量級，明確標「一般市場經驗區間」，
不捏造精確統計。缺口金額一律寫算式：基準下限 - 現有保額。
"""
from typing import Dict, List, Tuple

# 每類證據：(數字/區間, 說明, 來源標示)
EVIDENCE: Dict[str, List[Tuple[str, str, str]]] = {
    "醫療險": [
        ("單次住院部分負擔上限 5.7 萬元、全年累計 9.5 萬元",
         "健保住院部分負擔有法定上限，但不含病房差額、自費醫材與自費藥品，"
         "這些要另外自己付",
         "衛福部公告，2026 年適用金額"),
        ("單人病房差額約每日 3,000～8,000 元",
         "住 10 天光病房差額就是 3～8 萬元，不在健保部分負擔上限內",
         "一般市場經驗區間（各醫院收費不同）"),
        ("手術自費醫材常見數萬至數十萬元",
         "如特殊人工關節、心臟支架差額、達文西手術耗材，單次就可能超過 10 萬元",
         "一般市場經驗區間"),
    ],
    "癌症 / 重大傷病": [
        ("罹癌患者 64% 有自費醫療，自費藥品者 66% 花費 30 萬元以上、"
         "24.6% 超過 200 萬元",
         "健保給付有條件限制，新藥常需自費先行",
         "台灣癌症基金會癌友自費調查（公開報導引用）"),
        ("標靶藥物自費約每月 5～30 萬元、每年約 50～360 萬元",
         "依癌別與藥物差異大，一年療程就可能吃掉 100 萬元一次金",
         "一般市場經驗區間"),
        ("免疫治療自費約每月 10～25 萬元",
         "新式療法多未全面納入健保給付",
         "一般市場經驗區間"),
    ],
    "壽險 / 儲蓄": [
        ("平均每戶年消費支出 88.9 萬元、可支配所得 116.5 萬元、儲蓄 27.7 萬元",
         "家庭支柱身故後，家人每年仍要花約 89 萬元；保額除以年支出"
         "就是能撐幾年",
         "行政院主計總處 2024 年家庭收支調查"),
    ],
    "意外險": [
        ("平均每戶年消費支出 88.9 萬元",
         "意外失能同時造成收入中斷與照護支出，以年支出換算，"
         "100 萬元約撐 1.1 年、200 萬元約撐 2.2 年",
         "行政院主計總處 2024 年家庭收支調查換算"),
        ("失能照護費用每月數萬元起跳",
         "看護、復健、輔具長期支出，失能給付要同時 cover 收入中斷與照護",
         "一般市場經驗區間"),
    ],
}

# 主計總處 2024 家庭收支（元/年/戶）
HOUSEHOLD_ANNUAL_SPENDING = 889_000
HOUSEHOLD_DISPOSABLE_INCOME = 1_165_000


def evidence_lines(category: str) -> List[str]:
    """單一類別的證據條列（含來源標示）。"""
    return [f"• 依據：{figure}——{note}（{source}）"
            for figure, note, source in EVIDENCE.get(category, [])]


def gap_formula_line(category: str, amount: float,
                     benchmark: Tuple[int, int]) -> str:
    """還差多少（算法）：至少要有 - 現有保額 = 還差多少。"""
    low, high = benchmark
    if amount < low:
        gap = low - amount
        return (f"• 還差多少（算法）：至少要有 {low:,.0f} 元 - 現有 {amount:,.0f} 元"
                f" = 還差 {gap:,.0f} 元（補到比較安心的 {high:,.0f} 元"
                f"則差 {high - amount:,.0f} 元）")
    if amount < high:
        return (f"• 還差多少（算法）：已達至少要有的 {low:,.0f} 元，"
                f"距比較安心的 {high:,.0f} 元還差 {high - amount:,.0f} 元")
    return f"• 還差多少（算法）：現有 {amount:,.0f} 元已達比較安心的 {high:,.0f} 元，不缺"


def life_years_line(amount: float) -> str:
    """壽險保額換算能支撐幾年家庭支出（主計總處年消費支出）。"""
    years = amount / HOUSEHOLD_ANNUAL_SPENDING if amount > 0 else 0
    return (f"• 換算：保額 {amount:,.0f} 元 ÷ 平均每戶年消費支出 "
            f"{HOUSEHOLD_ANNUAL_SPENDING:,.0f} 元 ≈ 能支撐家庭支出 {years:.1f} 年"
            "（行政院主計總處 2024 年家庭收支調查）")


def evidence_prompt_text() -> str:
    """給 AI prompt 的證據清單：要求引用時連來源一起寫。"""
    parts = ["數據佐證（指出還差多少時必須引用對應證據並標來源，"
             "還差多少寫算法：至少要有的額度 - 現有保額 = 還差多少）："]
    for category, items in EVIDENCE.items():
        for figure, note, source in items:
            parts.append(f"- {category}：{figure}——{note}（{source}）")
    return "\n".join(parts)


def all_evidence_text() -> str:
    """「為什麼需要這個額度」完整證據清單。"""
    lines = ["📚 為什麼需要這個額度（數字依據）"]
    for category in EVIDENCE:
        lines.append(f"【{category}】")
        lines += evidence_lines(category)
    lines.append("• 說明：官方統計標名稱與年份；標「一般市場經驗區間」者"
                 "為費用量級參考，實際費用依醫院/藥物/療程而定。")
    return "\n".join(lines)
