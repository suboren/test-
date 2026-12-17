"""保單健診 Flex 圖表卡片：KPI + 各類險種保額橫條圖。

資料來源沿用 policy_analytics.summarize_user_policies 的彙總結果，
不改變任何計算口徑，只把純文字摘要改成圖表化呈現。
配色沿用理賠預審/通知卡片（深藍 #1B4F72、綠 #117864、深灰藍 #2E4053）。
"""
import logging
from typing import Dict, List, Optional, Tuple

from linebot.v3.messaging import FlexContainer, FlexMessage

from app import plain_reply
from app.checkup_benchmarks import (
    ACCIDENT_BENCHMARK, CANCER_BENCHMARK, MEDICAL_BENCHMARK)
from app.policy_analytics import UserPolicySummary

_BENCHMARKS = {
    "醫療險": MEDICAL_BENCHMARK,
    "癌症 / 重大傷病": CANCER_BENCHMARK,
    "意外險": ACCIDENT_BENCHMARK,
    "壽險 / 儲蓄": (3_000_000, 5_000_000),
}

logger = logging.getLogger(__name__)

# 險種配色（未知類別依序取備用色）
CATEGORY_COLORS: Dict[str, str] = {
    "癌症 / 重大傷病": "#C0392B",
    "意外險": "#E67E22",
    "醫療險": "#117864",
    "壽險 / 儲蓄": "#1B4F72",
    "其他 / 附約": "#7D8A99",
}
_FALLBACK_COLORS = ["#2E86C1", "#8E44AD", "#B7950B", "#148F77"]
_TRACK_COLOR = "#EAEDED"
_MIN_BAR_PERCENT = 2.0  # 極小保額仍看得見一小段 bar


def format_wan(value: float) -> str:
    """金額格式化：萬元一位小數（千分位）；未滿一萬顯示元。"""
    if abs(value) >= 10_000:
        return f"{value / 10_000:,.1f} 萬元"
    return f"{value:,.0f} 元"


def format_full(value: float) -> str:
    return f"{value:,.0f} 元"


def bar_percent(value: float, maximum: float) -> float:
    """bar 寬度百分比（依最大值比例）；0 或無最大值回 0，正值至少 _MIN_BAR_PERCENT。"""
    if value <= 0 or maximum <= 0:
        return 0.0
    return round(max(_MIN_BAR_PERCENT, min(100.0, value / maximum * 100)), 1)


def _text(t: str, **kw) -> dict:
    d = {"type": "text", "text": str(t)[:2000], "wrap": True}
    d.update(kw)
    return d


def _sorted_categories(summary: UserPolicySummary) -> List[Tuple[str, float, List[str]]]:
    """(類別, 數值保額, 非固定保額項目) 依保額由大到小；全空類別略過。"""
    rows = []
    for category, data in summary.coverage_by_category.items():
        num_sum = float(data.get("numeric_sum") or 0)
        extras = list(data.get("non_numeric_items") or [])
        if num_sum > 0 or extras:
            rows.append((category, num_sum, extras))
    rows.sort(key=lambda r: r[1], reverse=True)
    return rows


def _kpi_box(label: str, value: str, sub: str = "") -> dict:
    contents = [
        _text(label, size="xs", color="#5D6D7E"),
        _text(value, size="xl", weight="bold", color="#1B4F72"),
    ]
    if sub:
        contents.append(_text(sub, size="xs", color="#5D6D7E"))
    return {"type": "box", "layout": "vertical", "flex": 1,
            "backgroundColor": "#F4F8FB", "cornerRadius": "8px",
            "paddingAll": "12px", "contents": contents}


def _bar_row(category: str, amount: float, maximum: float, total: float,
             color: str) -> dict:
    share = f" · 佔 {amount / total * 100:.1f}%" if total > 0 else ""
    bench = _BENCHMARKS.get(category)
    if bench:
        light, light_label, light_color = plain_reply.status_light(
            amount / bench[1] if bench[1] else 0)
        status = f"{light} {light_label}"
    else:
        status, light_color = "⚪ 先看金額", "#5D6D7E"
    icon = plain_reply.category_icon(category)
    return {
        "type": "box", "layout": "vertical", "spacing": "xs", "margin": "md",
        "contents": [
            {"type": "box", "layout": "horizontal", "contents": [
                _text(f"{icon} {category}", size="sm", weight="bold",
                      color="#2C3E50", flex=3),
                _text(status, size="sm", weight="bold", color=light_color,
                      align="end", flex=2),
            ]},
            _text(f"{format_wan(amount)}{share}", size="lg", weight="bold",
                  color="#1B4F72"),
            {"type": "box", "layout": "horizontal", "height": "10px",
             "backgroundColor": _TRACK_COLOR, "cornerRadius": "5px",
             "contents": [
                 {"type": "box", "layout": "vertical", "height": "10px",
                  "width": f"{bar_percent(amount, maximum):g}%",
                  "backgroundColor": color, "cornerRadius": "5px",
                  "contents": []},
             ]},
            _text(format_full(amount), size="xs", color="#808B96", align="end"),
        ],
    }


_BENEFIT_COLORS = {
    "身故保障": "#1B4F72", "意外保障": "#E67E22", "醫療實支": "#117864",
    "癌症保障": "#C0392B", "重大傷病": "#8E44AD", "長期照護": "#2E86C1",
    "住院日額": "#148F77", "其他給付": "#7D8A99",
}


def _benefit_body(summary: UserPolicySummary) -> List[dict]:
    """保障彙總口徑：給付類別代表額 bar + 項目明細 + 住院日額區。"""
    from app.benefit_summary import HEADLINE_RULES, format_amount
    bs = summary.benefit_summary
    body: List[dict] = [_text("🛡️ 實際給付彙總（🟢夠了 🟡差一點 🔴不夠）",
                              weight="bold", size="md", color="#1B4F72",
                              margin="lg")]
    headlines = []
    for category, rows in bs.by_category().items():
        head = bs.headline(category)
        if head is not None and head.unit == "lump":
            headlines.append((category, head))
    maximum = max((h.amount for _, h in headlines), default=0.0)
    for category, head in headlines:
        bench = HEADLINE_RULES.get(category, ([], None))[1]
        if bench:
            light, light_label, light_color = plain_reply.status_light(
                head.amount / bench[1] if bench[1] else 0)
            status = f"{light} {light_label}"
        else:
            status, light_color = "⚪ 先看金額", "#5D6D7E"
        body.append({
            "type": "box", "layout": "vertical", "spacing": "xs",
            "margin": "md", "contents": [
                {"type": "box", "layout": "horizontal", "contents": [
                    _text(f"{plain_reply.category_icon(category)} {category}",
                          size="sm", weight="bold", color="#2C3E50", flex=3),
                    _text(status, size="sm", weight="bold",
                          color=light_color, align="end", flex=2)]},
                _text(f"{head.label} {format_amount(head)}", size="lg",
                      weight="bold", color="#1B4F72"),
                {"type": "box", "layout": "horizontal", "height": "10px",
                 "backgroundColor": _TRACK_COLOR, "cornerRadius": "5px",
                 "contents": [{"type": "box", "layout": "vertical",
                               "height": "10px",
                               "width": f"{bar_percent(head.amount, maximum):g}%",
                               "backgroundColor": _BENEFIT_COLORS.get(category, "#2E86C1"),
                               "cornerRadius": "5px", "contents": []}]},
            ]})
        for item in bs.by_category()[category]:
            if item is not head and item.unit == "lump":
                body.append(_text(f"• {item.label}：{format_amount(item)}",
                                  size="xs", color="#5D6D7E"))
    daily = [i for i in bs.items if i.unit in ("daily", "monthly")]
    if daily:
        body.append(_text("🏥 住院日額 / 月給付", weight="bold", size="sm",
                          color="#2E4053", margin="lg"))
        for item in daily:
            body.append(_text(f"• {item.label}：{format_amount(item)}",
                              size="sm", color="#2C3E50"))
    body.append(_text("※ 依您建檔的保障彙總（實際給付），不以保額加總判斷缺口。",
                      size="xs", color="#808B96", margin="md"))
    return body


def build_checkup_chart_bubble(summary: UserPolicySummary) -> Optional[dict]:
    """組 Flex bubble dict；無建檔資料回 None（呼叫端維持引導文字）。"""
    if summary.matched_rows == 0 and not summary.benefit_summary:
        return None

    categories = _sorted_categories(summary)
    numeric = [(c, v) for c, v, _ in categories if v > 0]
    maximum = max((v for _, v in numeric), default=0.0)
    total = sum(v for _, v in numeric)

    bs = summary.benefit_summary
    kpi_count = (bs.policy_count if bs and bs.policy_count
                 else summary.policy_count)
    if bs and bs.annual_premium_twd:
        premium_box = _kpi_box(
            "年繳保費（報表）", f"{bs.annual_premium_twd:,.0f} 元",
            "含外幣換算")
    else:
        premium_box = _kpi_box(
            "推估總年繳保費",
            f"約 {summary.estimated_annual_premium:,.0f} 元")
    body: List[dict] = [
        {"type": "box", "layout": "horizontal", "spacing": "sm", "contents": [
            _kpi_box("已建檔保單", f"{kpi_count} 張",
                     f"{summary.matched_rows} 筆明細"),
            premium_box,
        ]},
        {"type": "separator", "margin": "lg"},
    ]
    if not summary.benefit_summary:
        body.append(_text("🛡️ 各種保障有多少（🟢夠了 🟡差一點 🔴不夠）",
                          weight="bold", size="md", color="#1B4F72",
                          margin="lg"))

    if summary.benefit_summary:
        body.extend(_benefit_body(summary))
    elif numeric:
        for i, (category, amount) in enumerate(numeric):
            color = CATEGORY_COLORS.get(
                category, _FALLBACK_COLORS[i % len(_FALLBACK_COLORS)])
            body.append(_bar_row(category, amount, maximum, total, color))
    else:
        body.append(_text("尚無可辨識的固定保額（計畫別/日額型保障見下方）",
                          size="sm", color="#5D6D7E", margin="md"))

    extras = ([] if summary.benefit_summary else
              [f"{cat}：{'、'.join(items)}"
               for cat, _, items in categories if items])
    if extras:
        body.append(_text("📄 另外還有沒換算成金額的保障", weight="bold", size="sm",
                          color="#2E4053", margin="lg"))
        for line in extras[:5]:
            body.append(_text(f"• {line}", size="xs", color="#5D6D7E"))

    if not summary.benefit_summary:
        body.append(_text(
            "⚠️ 目前以保額加總估算，可能與實際給付不同；"
            "上傳保障彙總圖或輸入「保障彙總建檔」可修正口徑。",
            size="xs", color="#B7950B", margin="lg"))
    notes = list(dict.fromkeys(summary.premium_notes))
    if notes:
        body.append(_text("⚠️ 金額怎麼算的", weight="bold", size="sm",
                          color="#2E4053", margin="lg"))
        for note in notes[:4]:
            body.append(_text(f"• {note}", size="xs", color="#5D6D7E"))

    owner = (getattr(summary, "display_name", "") or "").strip()
    return {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical",
                   "backgroundColor": "#1B4F72", "paddingAll": "16px",
                   "contents": [
                       _text("📊 保單健診", color="#FFFFFF",
                             weight="bold", size="lg"),
                       _text(f"這是{owner}的保單健診" if owner
                             else "這是您的保單健診",
                             color="#FFFFFF", size="sm", weight="bold"),
                       _text("依保障彙總（實際給付）" if summary.benefit_summary else "個人保單保費與保障摘要（保額加總）", color="#D6EAF8",
                             size="sm"),
                   ]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px",
                   "contents": plain_reply.detail_buttons("checkup") + [
                       _text("※ 保費換算成年繳；實際以正式保單為準。",
                             size="xs", color="#808B96"),
                   ]},
    }


def build_checkup_chart_card(summary: UserPolicySummary) -> Optional[FlexMessage]:
    """健診圖表卡片；無資料回 None，建立失敗拋出例外由呼叫端 fallback 純文字。"""
    bubble = build_checkup_chart_bubble(summary)
    if bubble is None:
        return None
    owner = (getattr(summary, "display_name", "") or "").strip()
    alt = (f"📊 {'這是' + owner + '的保單健診' if owner else '保單健診'}："
           f"已建檔 {summary.policy_count} 張保單"
           f"（{summary.matched_rows} 筆明細），"
           f"推估總年繳保費約 {summary.estimated_annual_premium:,.0f} 元")
    return FlexMessage(alt_text=alt[:400],
                       contents=FlexContainer.from_dict(bubble))
