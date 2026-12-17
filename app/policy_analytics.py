import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

# 順序很重要：必須先比對「半年」再比對「年」，否則「半年繳」會被誤判為年繳
FREQUENCY_RULES: List[Tuple[str, int]] = [
    ("躉", 0),  # 躉繳：一次繳清，不列入年繳保費推估
    ("半年", 2),
    ("季", 4),
    ("月", 12),
    ("年", 1),
]

# 順序很重要：較專門的類別放前面（例如「防癌醫療」應歸癌症、「意外傷害醫療」應歸意外）
CATEGORY_RULES: List[Tuple[str, List[str]]] = [
    ("癌症 / 重大傷病", ["防癌", "癌症", "重大傷病", "重大疾病", "特定傷病"]),
    ("意外險", ["意外", "傷害", "骨折", "交通"]),
    ("醫療險", ["醫療", "住院", "日額", "實支實付", "手術", "看護", "長照", "健康"]),
    ("壽險 / 儲蓄", ["壽險", "終身壽", "定期壽", "還本", "增額", "利率變動", "年金"]),
]
OTHER_CATEGORY = "其他 / 附約"

# 保額欄位若含這些字，代表不是固定總保額（計畫別、日額、單位數…），不納入數值加總
NON_FIXED_AMOUNT_MARKERS = ["計畫", "日額", "每日", "/日", "／日", "每天", "單位", "倍", "型"]


@dataclass
class UserPolicySummary:
    user_id: str
    matched_rows: int = 0
    policy_count: int = 0
    estimated_annual_premium: float = 0.0
    premium_notes: List[str] = field(default_factory=list)
    coverage_by_category: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # 保障彙總（實際給付）；有值時健診優先用它判斷，無值才用保額加總
    benefit_summary: Any = None
    # 好友 LINE 顯示名稱（辨識這份健診是哪位好友的；取不到留空顯示「您」）
    display_name: str = ""

    @property
    def coverage_basis(self) -> str:
        return "benefit_summary" if self.benefit_summary else "face_amount_sum"


def _parse_amount_to_yuan(raw_value: Optional[str]) -> Optional[float]:
    if raw_value is None:
        return None
    text = str(raw_value).strip().replace(",", "").replace("，", "")
    if not text:
        return None
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(億|萬|千)?", text)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2)
    return number * {"億": 100_000_000, "萬": 10_000, "千": 1_000}.get(unit, 1)


def _parse_coverage_amount(raw_value: str) -> Optional[float]:
    if any(marker in raw_value for marker in NON_FIXED_AMOUNT_MARKERS):
        return None
    return _parse_amount_to_yuan(raw_value)


def _get_frequency_multiplier(payment_freq: Optional[str]) -> Tuple[int, bool]:
    if not payment_freq:
        return 1, False
    for key, mult in FREQUENCY_RULES:
        if key in payment_freq:
            return mult, True
    return 1, False


def _classify_coverage(plan_name: str, plan_type: str) -> str:
    combined = f"{plan_name} {plan_type}"
    for category, keywords in CATEGORY_RULES:
        if any(kw in combined for kw in keywords):
            return category
    return OTHER_CATEGORY


def _cell(row: Dict[str, Any], key: str) -> str:
    return str(row.get(key, "") or "").strip()


def _policy_group_key(row: Dict[str, Any]) -> str:
    insurer = _cell(row, "保險公司")
    policy_no = _cell(row, "保單號碼")
    if policy_no:
        return f"{insurer}|{policy_no}"
    return f"{insurer}|{_cell(row, '生效日期')}|{_cell(row, '建檔時間')[:10]}"


def summarize_user_policies(rows: List[Dict[str, Any]], target_user_id: str,
                            benefit_summary: Any = None) -> UserPolicySummary:
    """依 LINE User ID 彙整保費與保額。

    - 依保單分組：同一張保單重複上傳時，相同險種只計一次（保留最新一筆）
    - 保費：每張保單若有「總保費」就只用總保費；沒有才加總「單項保費」，兩者不會重複計算
    - 繳別換算：年繳×1、半年繳×2、季繳×4、月繳×12；躉繳不列入年繳推估
    """
    summary = UserPolicySummary(user_id=target_user_id,
                                benefit_summary=benefit_summary)
    for cat_name, _ in CATEGORY_RULES:
        summary.coverage_by_category[cat_name] = {"numeric_sum": 0.0, "non_numeric_items": []}
    summary.coverage_by_category[OTHER_CATEGORY] = {"numeric_sum": 0.0, "non_numeric_items": []}

    user_rows = [r for r in rows if _cell(r, "LINE User ID") == target_user_id]
    summary.matched_rows = len(user_rows)

    groups: Dict[str, Dict[str, Any]] = {}
    for row in user_rows:  # 試算表依時間順序附加，後面的覆蓋前面的
        g = groups.setdefault(
            _policy_group_key(row),
            {"label": _cell(row, "保險公司") or "未標明保險公司", "freq": "", "total": "", "items": {}},
        )
        if _cell(row, "繳別"):
            g["freq"] = _cell(row, "繳別")
        if _cell(row, "總保費"):
            g["total"] = _cell(row, "總保費")
        plan_name = _cell(row, "險種名稱")
        if plan_name:
            item_key = (plan_name, _cell(row, "保額/計畫別"), _cell(row, "繳費年期"))
            g["items"][item_key] = row

    summary.policy_count = len(groups)

    for g in groups.values():
        multiplier, recognized = _get_frequency_multiplier(g["freq"])
        if g["freq"] and not recognized:
            summary.premium_notes.append(f"繳別「{g['freq']}」無法辨識，暫以年繳（×1）計算。")
        elif not g["freq"]:
            summary.premium_notes.append(f"{g['label']} 的保單未標示繳別，暫以年繳（×1）計算。")

        if multiplier == 0:
            summary.premium_notes.append(f"{g['label']} 的保單為躉繳，不列入年繳保費推估。")
        else:
            total_amt = _parse_amount_to_yuan(g["total"])
            if total_amt is not None:
                summary.estimated_annual_premium += total_amt * multiplier
            else:
                item_amounts = [
                    _parse_amount_to_yuan(_cell(r, "單項保費")) for r in g["items"].values()
                ]
                known = [a for a in item_amounts if a is not None]
                summary.estimated_annual_premium += sum(known) * multiplier
                if len(known) < len(item_amounts):
                    summary.premium_notes.append(
                        f"{g['label']} 的保單有險種未顯示保費，推估保費可能偏低。"
                    )

        for (plan_name, sum_insured_raw, _), row in g["items"].items():
            category = _classify_coverage(plan_name, _cell(row, "主/附約"))
            bucket = summary.coverage_by_category[category]
            amount = _parse_coverage_amount(sum_insured_raw) if sum_insured_raw else None
            if amount is not None:
                bucket["numeric_sum"] += amount
            elif sum_insured_raw:
                bucket["non_numeric_items"].append(f"{plan_name}（{sum_insured_raw}）")

    return summary


def _fmt_yuan(value: float) -> str:
    if value >= 100_000_000:
        return f"{value / 100_000_000:,.2f}".rstrip("0").rstrip(".") + f" 億元（{value:,.0f} 元）"
    if value >= 10_000:
        return f"{value / 10_000:,.2f}".rstrip("0").rstrip(".") + f" 萬元（{value:,.0f} 元）"
    return f"{value:,.0f} 元"


FACE_AMOUNT_BASIS_NOTE = (
    "※ 目前以各保單「保額」加總估算，可能與實際給付彙總差距很大；"
    "上傳保障彙總圖或輸入「保障彙總建檔」後，健診會改依實際給付判斷。")


def format_user_summary_text(summary: UserPolicySummary) -> str:
    if summary.matched_rows == 0 and not summary.benefit_summary:
        return "查無您的保單明細紀錄。"

    owner = (summary.display_name or "").strip()
    lines = [
        f"📊 這是{owner}的保單健診" if owner else "📊 這是您的保單健診",
        "個人保單保費與保障摘要",
        f"• 已建檔保單：{summary.policy_count} 張（{summary.matched_rows} 筆明細）",
        f"• 推估總年繳保費：約 {summary.estimated_annual_premium:,.0f} 元",
        "",
        "🛡️ 各類險種保額摘要：",
    ]

    if summary.benefit_summary:
        from app.benefit_summary import format_benefit_summary_text
        lines.append("")
        lines.append(format_benefit_summary_text(summary.benefit_summary))
        lines.append("")
        lines.append("（以下保額加總僅供對照，不作為缺口判斷依據）")
    has_coverage = False
    for category, data in summary.coverage_by_category.items():
        num_sum = data["numeric_sum"]
        extras = data["non_numeric_items"]
        if num_sum <= 0 and not extras:
            continue
        has_coverage = True
        parts = []
        if num_sum > 0:
            parts.append(_fmt_yuan(num_sum))
        if extras:
            parts.append(f"另含非固定保額項目：{'、'.join(extras)}")
        lines.append(f"• {category}：{'；'.join(parts)}")
    if not has_coverage:
        lines.append("• （尚無可辨識的險種保額）")

    if summary.premium_notes:
        lines.append("\n⚠️ 換算備註：")
        for note in dict.fromkeys(summary.premium_notes):
            lines.append(f"• {note}")

    if not summary.benefit_summary:
        lines.append("\n" + FACE_AMOUNT_BASIS_NOTE)
    lines.append(
        "\n※ 保費以每期金額依繳別換算為年繳；金額由試算表欄位自動換算，實際保障與保費仍以正式保單為準。"
    )
    return "\n".join(lines)
