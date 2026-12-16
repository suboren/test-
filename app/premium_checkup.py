"""動態預算與無痛換約最佳化引擎（保費體檢）。

掃描保戶建檔保單（DB 優先、Sheets 備援，列格式與健診相同），
標示重複性高、CP 值低的險種（終身醫療、還本/儲蓄佔保費高、
重複醫療附約），以保費佔比 vs 保額佔比數字呈現；機會成本用
情境算術（差額年繳 × 年數 × 假設報酬率區間，明標假設非保證，
不推薦特定投資商品）。

換約防呆：任何「解約/換約」建議前強制健康告知檢核清單；
任一勾選 → 強烈警告切勿先解舊單（避免舊單解掉、新單拒保的
空窗期）；全否才給換約步驟（先投新 → 核保通過 → 再解舊）。
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from linebot.v3.messaging import FlexContainer, FlexMessage

from app import plain_reply
from app.policy_analytics import _classify_coverage, _parse_coverage_amount
from app.policy_sync import parse_amount, parse_freq
from app.preclaim_calc import fmt_money, mask_policy_number

logger = logging.getLogger("insurance-line-bot")

TRIGGERS = ("保費體檢", "保費瘦身", "無痛換約", "換約評估", "保單瘦身")
DISCLAIMER = (
    "⚠️ 這是粗估討論，不是叫你解約。解約可能少拿錢、保障中斷、"
    "新保單要重新等，調整前請顧問逐張核對。"
)
INTRO = (
    "🧾 保費體檢：幫你找重複買、保費高但保障少的保單。\n"
    "⚠️ 換約前先做健康檢核，身體有狀況不要先解舊單。"
)

SAVINGS_WORDS = ("還本", "增額", "利率變動", "年金", "儲蓄", "美元", "外幣")
REAL_EXPENSE_WORDS = ("實支", "雜費", "住院醫療", "醫療費用")

# 健康告知檢核清單（換約前強制）：code -> 顯示文字
HEALTH_ITEMS = [
    ("chronic", "高血壓／糖尿病／高血脂（三高）"),
    ("nodule", "結節／息肉／囊腫追蹤中"),
    ("recent_care", "近 2 年就醫／住院／手術紀錄"),
    ("medication", "目前服藥中（慢性處方箋）"),
    ("rejected", "曾被拒保／加費／除外承保"),
]
HEALTH_LABELS = dict(HEALTH_ITEMS)

# 機會成本情境假設（明標非保證）
ASSUMED_RELEASE_RATIO = 0.5   # 情境假設：調整後釋出候選保費的 50%（定期險保費需實際試算）
ASSUMED_RATES = (0.0, 0.03, 0.05)
ASSUMED_YEARS = (10, 20)


def is_trigger(text: str) -> bool:
    return (text or "").strip() in TRIGGERS


def _cell(row: Dict[str, Any], key: str) -> str:
    return str(row.get(key, "") or "").strip()


@dataclass
class PremiumItem:
    insurer: str
    policy_no: str
    plan_name: str
    plan_type: str
    category: str
    annual_premium: float = 0.0
    currency: str = "TWD"
    coverage: Optional[float] = None
    premium_share: float = 0.0
    coverage_share: float = 0.0
    flags: List[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        no = f"（保單 {self.policy_no}）" if self.policy_no else ""
        return f"{self.insurer} {self.plan_name}{no}"


@dataclass
class PremiumReport:
    items: List[PremiumItem] = field(default_factory=list)
    total_premium: float = 0.0
    total_coverage: float = 0.0
    policy_count: int = 0

    @property
    def flagged(self) -> List[PremiumItem]:
        return [i for i in self.items if i.flags]

    @property
    def candidate_premium(self) -> float:
        return sum(i.annual_premium for i in self.flagged)


def analyze(rows: List[Dict[str, Any]]) -> PremiumReport:
    """建檔列 → 保費體檢報告（去重同保單同險種，保費年化）。"""
    report = PremiumReport()
    groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for row in rows:
        if not _cell(row, "險種名稱"):
            continue
        key = (_cell(row, "保險公司"), _cell(row, "保單號碼"))
        groups.setdefault(key, []).append(row)
    report.policy_count = len(groups)

    seen = set()
    for (insurer, policy_no), grows in groups.items():
        for row in grows:
            plan_name = _cell(row, "險種名稱")
            dedupe_key = (insurer, policy_no, plan_name, _cell(row, "保額/計畫別"))
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            _, periods, _ = parse_freq(_cell(row, "繳別"))
            item_amt, currency = parse_amount(_cell(row, "單項保費"))
            if item_amt is None and len(grows) == 1:
                item_amt, currency = parse_amount(_cell(row, "總保費"))
            annual = (item_amt or 0.0) * periods
            coverage = _parse_coverage_amount(_cell(row, "保額/計畫別")) \
                if _cell(row, "保額/計畫別") else None
            report.items.append(PremiumItem(
                insurer=insurer or "未標明保險公司",
                policy_no=mask_policy_number(policy_no),
                plan_name=plan_name,
                plan_type=_cell(row, "主/附約"),
                category=_classify_coverage(plan_name, _cell(row, "主/附約")),
                annual_premium=annual,
                currency=currency,
                coverage=coverage,
            ))

    report.total_premium = sum(i.annual_premium for i in report.items)
    report.total_coverage = sum(i.coverage or 0 for i in report.items)
    for item in report.items:
        item.premium_share = item.annual_premium / report.total_premium \
            if report.total_premium else 0.0
        item.coverage_share = (item.coverage or 0) / report.total_coverage \
            if report.total_coverage else 0.0

    _flag_items(report)
    report.items.sort(key=lambda i: (bool(i.flags), i.annual_premium), reverse=True)
    return report


def _flag_items(report: PremiumReport) -> None:
    medical_items = [i for i in report.items if i.category == "醫療險"]
    real_expense = [i for i in medical_items
                    if any(w in i.plan_name for w in REAL_EXPENSE_WORDS)]
    for item in report.items:
        name = item.plan_name
        if "終身" in name and item.category == "醫療險":
            item.flags.append(
                "終身醫療：保費通常明顯高於定期醫療，同預算換定期險可拉高實支限額")
        if any(w in name for w in SAVINGS_WORDS):
            item.flags.append(
                "還本/儲蓄型：保費多數在累積現金價值，保障槓桿低；"
                "先確認保障缺口補足後再談儲蓄")
        if item.category == "醫療險" and len(medical_items) >= 3:
            item.flags.append(
                f"重複醫療保障：全戶共 {len(medical_items)} 項醫療險，"
                "實支實付同一費用不得重複申請超過實際支出，注意正本/副本受理")
        elif item in real_expense and len(real_expense) >= 2:
            item.flags.append(
                f"重複實支實付：共 {len(real_expense)} 張，理賠受實際支出與正副本規定限制")
        if item.premium_share >= 0.20 and item.coverage is not None \
                and item.coverage_share <= 0.10 and report.total_coverage > 0:
            item.flags.append(
                f"CP 值低：保費佔 {item.premium_share:.0%}，保額只佔 {item.coverage_share:.0%}")
        if item.currency != "TWD":
            item.flags.append(f"外幣保單（{item.currency}）：保費以原幣計，佔比僅供參考")


def opportunity_cost(annual_diff: float, years: int, rate: float) -> float:
    """每年差額投入的未來值（年金終值）；rate=0 時為本金累計。"""
    if annual_diff <= 0 or years <= 0:
        return 0.0
    if rate == 0:
        return annual_diff * years
    return annual_diff * (((1 + rate) ** years - 1) / rate)


def opportunity_lines(report: PremiumReport) -> List[str]:
    """機會成本情境算術（假設明標，不推薦投資商品）。"""
    candidate = report.candidate_premium
    if candidate <= 0:
        return []
    diff = candidate * ASSUMED_RELEASE_RATIO
    lines = [
        f"瘦身候選年繳合計約 {fmt_money(candidate)}。"
        f"情境假設（非保證）：改定期險後每年釋出差額約 {fmt_money(diff)}"
        f"（以候選保費 {ASSUMED_RELEASE_RATIO:.0%} 估，定期險實際保費依年齡/體況試算），"
        "差額自行運用（不推薦特定投資商品）之累計：",
    ]
    for years in ASSUMED_YEARS:
        parts = []
        for rate in ASSUMED_RATES:
            fv = opportunity_cost(diff, years, rate)
            label = "不投資只存下" if rate == 0 else f"假設年報酬 {rate:.0%}"
            parts.append(f"{label}約 {fmt_money(fv)}")
        lines.append(f"• {years} 年：{'；'.join(parts)}")
    lines.append("※ 報酬率為情境假設、非保證，投資有風險；保障調整以補足缺口為優先。")
    return lines


def format_report_text(report: PremiumReport) -> str:
    if not report.items:
        return (
            "🧾 保費體檢需要你的建檔保單才能掃描，目前查不到紀錄。\n\n"
            "請先傳「保單首頁」或「保障明細表」照片建檔，或輸入「同步保單」，"
            "我就能逐張算保費佔比與保額佔比，找出重複與低 CP 值險種。"
        )
    lines = [
        "🧾 保費體檢結果",
        f"• 已建檔保單 {report.policy_count} 張、{len(report.items)} 項保障",
        f"• 推估總年繳保費約 {fmt_money(report.total_premium)}",
        "",
    ]
    if report.flagged:
        lines.append(f"🔍 冗餘/低 CP 值候選（{len(report.flagged)} 項）：")
        for item in report.flagged:
            coverage_text = fmt_money(item.coverage) if item.coverage else "額度未建檔"
            lines.append(
                f"• {item.label}：年繳 {fmt_money(item.annual_premium)}"
                f"（保費佔 {item.premium_share:.0%}）、保額 {coverage_text}"
                f"（保額佔 {item.coverage_share:.0%}）")
            for flag in item.flags:
                lines.append(f"  └ {flag}")
        lines += ["", "💰 機會成本試算："] + opportunity_lines(report)
    else:
        lines.append("✅ 未偵測到明顯重複或低 CP 值險種，保費結構相對健康。")
        lines.append("仍建議定期檢視保障缺口（輸入「保單健診」看額度是否足夠）。")
    lines += [
        "",
        "🛡️ 換約前先點「健康告知檢核」逐項確認；"
        "身體有狀況不要先解舊單，避免新單買不到、舊單又沒了。",
        "",
        DISCLAIMER,
    ]
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def short_report_text(report: PremiumReport) -> str:
    """第一層短結論：幾項要檢討、一年花多少、先做什麼。"""
    if not report.items:
        return plain_reply.short_text(format_report_text(report), max_lines=4)
    lines = ["🧾 先看結論",
             f"📋 {report.policy_count} 張保單，一年約 {fmt_money(report.total_premium)}。"]
    if report.flagged:
        lines.append(f"🟡 有 {len(report.flagged)} 項可以先檢討，"
                     f"一年約 {fmt_money(report.candidate_premium)}。")
        lines.append("👉 先做健康檢核，不要直接解約。")
    else:
        lines.append("🟢 沒看到明顯重複買或保費高保障少的保單。")
    lines.append("👇 點「看為什麼」看哪幾張、為什麼。")
    return plain_reply.short_text("\n".join(lines))


def reason_report_text(report: PremiumReport) -> str:
    """第二層：被標示保單與原因（不含完整試算表）。"""
    if not report.flagged:
        return short_report_text(report)
    lines = ["🤔 為什麼這幾項要先檢討"]
    for item in report.flagged[:8]:
        lines.append(f"🟡 {item.label}：一年 {fmt_money(item.annual_premium)}"
                     f"（保費佔 {item.premium_share:.0%}）")
        for flag in item.flags[:2]:
            lines.append(f"　{flag}")
    lines += ["", "💰 省下來的錢可以怎麼用："] + opportunity_lines(report)[:3]
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def detail_report_text(report: PremiumReport) -> str:
    return format_report_text(report)


def short_health_text(checked) -> str:
    checked = [c for c in (checked or []) if c in HEALTH_LABELS]
    if checked:
        return plain_reply.short_text(
            "⛔ 先不要解舊單\n"
            "🔴 你有身體狀況項目，新保單可能買不到或變貴。\n"
            "👉 順序：保留舊單 → 先買新單 → 審核通過 → 再決定舊單。\n"
            "👇 點「看詳細說明」看完整提醒。")
    return plain_reply.short_text(
        "✅ 健康檢核：五項都沒有\n"
        "🟢 可以評估換約，但順序不能顛倒。\n"
        "👉 先買新單、審核通過、等新保單開始賠，再解舊單。\n"
        "👇 點「看詳細說明」看五個步驟。")


# ---------------------------------------------------------------- 健康檢核
class HealthCheckSessionStore:
    """健康檢核勾選狀態（記憶體、TTL 30 分鐘，不寫 DB）。"""

    def __init__(self, ttl_seconds: int = 30 * 60):
        self.ttl = ttl_seconds
        self._sessions: Dict[str, dict] = {}
        self._lock = threading.Lock()

    def start(self, user_key: str) -> dict:
        with self._lock:
            self._sessions[user_key] = {"checked": set(),
                                        "expires": time.time() + self.ttl}
            return self._sessions[user_key]

    def get(self, user_key: str) -> Optional[dict]:
        with self._lock:
            s = self._sessions.get(user_key)
            if not s or s["expires"] <= time.time():
                self._sessions.pop(user_key, None)
                return None
            return s

    def toggle(self, user_key: str, code: str) -> Optional[set]:
        s = self.get(user_key)
        if s is None or code not in HEALTH_LABELS:
            return None
        with self._lock:
            if code in s["checked"]:
                s["checked"].discard(code)
            else:
                s["checked"].add(code)
            s["expires"] = time.time() + self.ttl
            return set(s["checked"])

    def clear(self, user_key: str) -> None:
        with self._lock:
            self._sessions.pop(user_key, None)


health_sessions = HealthCheckSessionStore()


def evaluate_health(checked) -> str:
    """檢核結果：任一勾選 → 強烈警告；全否 → 換約步驟。"""
    checked = [c for c in (checked or []) if c in HEALTH_LABELS]
    if checked:
        items = "、".join(HEALTH_LABELS[c] for c in checked)
        return (
            "⛔ 健康檢核結果：有體況項目（" + items + "）\n\n"
            "強烈警告：切勿先解約舊保單！\n"
            "• 有體況時新保單可能被拒保、加費或除外承保，先解舊單會陷入"
            "「舊單解掉、新單拒保」的保障空窗期，期間發生事故完全沒保障。\n"
            "• 正確順序：保留舊單 → 先投保新單並誠實健康告知 → "
            "新單核保通過、生效且等待期起算後 → 再評估是否解舊單。\n"
            "• 舊單若已繳費多年，先查解約金與保障價值，很多情況保留舊單、"
            "只補缺口比換約划算。\n"
            "• 建議輸入「找顧問」由顧問依體況逐項評估，不要自行解約。\n\n"
            + DISCLAIMER
        )
    return (
        "✅ 健康檢核結果：五項皆無，體況相對單純。\n\n"
        "換約安全步驟（順序不可顛倒）：\n"
        "1. 先投保新保單，誠實填寫健康告知（不實告知可能被解除契約）。\n"
        "2. 等新單核保通過、繳費生效，確認保障內容與額度無誤。\n"
        "3. 注意新單等待期重新起算（疾病等待期常見 30 天、癌症 90 天，依條款），"
        "等待期內舊單先不要解。\n"
        "4. 新單生效且等待期過後，再辦舊單解約/減額繳清，並確認解約金金額。\n"
        "5. 全程保留文件與核保通知，保障不要出現空窗。\n\n"
        + DISCLAIMER
    )


# ---------------------------------------------------------------- Flex 卡片
def _flex(alt: str, bubble: dict) -> FlexMessage:
    return FlexMessage(alt_text=alt, contents=FlexContainer.from_dict(bubble))


def _button(label: str, action: str, display: str, primary: bool = False,
            **params) -> dict:
    data = urlencode({"action": action, **params})
    btn = {
        "type": "button",
        "style": "primary" if primary else "secondary",
        "height": "sm",
        "action": {"type": "postback", "label": label[:40],
                   "data": data, "displayText": display},
    }
    if primary:
        btn["color"] = "#2F855A"
    return btn


def build_report_card(report: PremiumReport) -> FlexMessage:
    flagged = report.flagged
    body = [
        {"type": "text", "wrap": True, "size": "sm",
         "text": f"📋 {report.policy_count} 張保單、{len(report.items)} 項保障"},
        {"type": "text", "wrap": True, "size": "xl", "weight": "bold",
         "color": "#744210",
         "text": f"一年約 {fmt_money(report.total_premium)}"},
    ]
    if flagged:
        body.append({"type": "text", "wrap": True, "size": "sm", "weight": "bold",
                     "margin": "md",
                     "text": f"🟡 有 {len(flagged)} 項可以先檢討，"
                             f"一年約 {fmt_money(report.candidate_premium)}"})
        for item in flagged[:5]:
            body.append({"type": "text", "wrap": True, "size": "sm", "margin": "sm",
                         "text": f"🟡 {item.label}"})
            body.append({"type": "text", "wrap": True, "size": "lg",
                         "weight": "bold", "color": "#9C4221",
                         "text": f"一年 {fmt_money(item.annual_premium)}"
                                 f"（佔保費 {item.premium_share:.0%}）"})
            body.append({"type": "box", "layout": "horizontal", "height": "8px",
                         "backgroundColor": "#EAEDED", "cornerRadius": "4px",
                         "contents": [{"type": "box", "layout": "vertical",
                                       "height": "8px",
                                       "width": f"{max(min(item.premium_share * 100, 100), 2):.0f}%",
                                       "backgroundColor": "#DD6B20",
                                       "cornerRadius": "4px", "contents": []}]})
    else:
        body.append({"type": "text", "wrap": True, "size": "sm", "margin": "md",
                     "text": "🟢 沒看到明顯重複買或保費高保障少的保單。"})
    body.append({"type": "text", "wrap": True, "size": "xs", "color": "#888888",
                 "margin": "md",
                 "text": "換約前務必先做健康告知檢核，有體況切勿先解舊單。"})
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#744210",
                   "paddingAll": "16px", "contents": [
                       {"type": "text", "text": "🧾 保費體檢", "color": "#FFFFFF",
                        "weight": "bold", "size": "lg"}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents":
                       plain_reply.detail_buttons("premium") + [
                       _button("🛡️ 健康告知檢核（換約前必做）", "premium_health_check",
                               "健康告知檢核", primary=True),
                       _button("👨‍💼 找顧問評估換約", "contact_advisor", "找顧問"),
                   ]},
    }
    return _flex("保費體檢結果", bubble)


def build_health_card(checked=None) -> FlexMessage:
    checked = set(checked or [])
    body = [{"type": "text", "wrap": True, "size": "sm",
             "text": "換約/解約前強制檢核：點選你符合的項目（可複選，再點一次取消），"
                     "完成後按「完成檢核」。有任何一項，都不要先解舊單。"}]
    for code, label in HEALTH_ITEMS:
        mark = "☑️" if code in checked else "⬜"
        body.append(_button(f"{mark} {label}", "health_toggle", label, item=code))
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#9B2C2C",
                   "paddingAll": "16px", "contents": [
                       {"type": "text", "text": "🛡️ 健康告知檢核", "color": "#FFFFFF",
                        "weight": "bold", "size": "lg"}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": [
                       _button("✅ 完成檢核", "health_done", "完成健康檢核", primary=True),
                       _button("以上皆無", "health_none", "健康檢核以上皆無"),
                   ]},
    }
    return _flex("健康告知檢核", bubble)
