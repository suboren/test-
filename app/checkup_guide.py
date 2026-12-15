"""保單健診引導式問答：點選問題 → 依個人保單數據一步步解答到要點。

流程：健診圖表卡片後附問題按鈕卡（postback action=checkup_q&q=<code>），
點選後依 Sheets 彙總摘要 + DB 保單（到期/繳費日）產生要點式解答，
再附下一題按鈕（已問過的不再推薦），最後引導「找顧問討論」
（action=contact_advisor，走既有諮詢登記）。

解答優先用 Gemini（引用實際數字、不捏造）；無金鑰或失敗時用
規則式模板依數字回答。點選問題走 postback，不進文字 dedupe。
"""
import logging
import threading
import time
from datetime import date
from typing import Dict, List, Optional, Set, Tuple

from linebot.v3.messaging import FlexContainer, FlexMessage

from app import config
from app.checkup_chart import format_full, format_wan
from app.policy_analytics import UserPolicySummary, format_user_summary_text

logger = logging.getLogger(__name__)

DISCLAIMER = "※ 以上依建檔資料整理，僅供檢視參考，非正式保險規劃建議；實際保障以保單條款為準。"

QUESTIONS: List[Tuple[str, str]] = [
    ("gap", "我的保障缺口在哪？"),
    ("premium", "保費會不會太高？"),
    ("medical", "醫療險夠不夠？"),
    ("cancer", "癌症保障夠嗎？"),
    ("expiry", "哪些保單快到期/繳費期滿？"),
    ("accident", "意外險涵蓋什麼？"),
]
QUESTION_LABELS = dict(QUESTIONS)

SESSION_TTL_SECONDS = 30 * 60


class CheckupGuideSessions:
    """記住每位使用者在本次健診已點選的問題，避免重複推薦。"""

    def __init__(self, ttl_seconds: int = SESSION_TTL_SECONDS):
        self.ttl = ttl_seconds
        self._asked: Dict[str, Tuple[Set[str], float]] = {}
        self._lock = threading.Lock()

    def reset(self, user_id: str) -> None:
        with self._lock:
            self._asked[user_id] = (set(), time.time() + self.ttl)

    def mark_asked(self, user_id: str, code: str) -> Set[str]:
        with self._lock:
            asked, _ = self._asked.get(user_id, (set(), 0.0))
            asked = set(asked) | {code}
            self._asked[user_id] = (asked, time.time() + self.ttl)
            return asked

    def asked(self, user_id: str) -> Set[str]:
        with self._lock:
            asked, expires = self._asked.get(user_id, (set(), 0.0))
            return set(asked) if expires > time.time() else set()

    def clear(self, user_id: str) -> None:
        with self._lock:
            self._asked.pop(user_id, None)


sessions = CheckupGuideSessions()


def remaining_questions(asked: Set[str]) -> List[Tuple[str, str]]:
    return [(code, label) for code, label in QUESTIONS if code not in asked]


def _text(t: str, **kw) -> dict:
    d = {"type": "text", "text": str(t)[:2000], "wrap": True}
    d.update(kw)
    return d


def _postback_button(label: str, data: str, color: Optional[str] = None) -> dict:
    b = {"type": "button", "style": "primary" if color else "secondary",
         "height": "sm",
         "action": {"type": "postback", "label": label[:40], "data": data,
                    "displayText": label[:40]}}
    if color:
        b["color"] = color
    return b


def build_question_card(asked: Optional[Set[str]] = None) -> FlexMessage:
    """下一步問題按鈕卡：只列未問過的問題，永遠附「找顧問討論」。"""
    remaining = remaining_questions(asked or set())
    if remaining:
        header = "🧭 接著想先看哪個要點？"
        intro = "點選問題，我依您的保單數據一步步解答："
        buttons = [_postback_button(label, f"action=checkup_q&q={code}")
                   for code, label in remaining]
    else:
        header = "✅ 健診要點看完了"
        intro = "常見問題都看過了。想針對您的狀況深入討論，或重新跑一次健診都可以："
        buttons = [_postback_button("重新保單健診", "action=run_policy_checkup")]
    buttons.append(_postback_button("👨‍💼 找顧問討論", "action=contact_advisor",
                                    "#1B4F72"))
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical",
                   "backgroundColor": "#2E4053", "paddingAll": "16px",
                   "contents": [_text(header, color="#FFFFFF",
                                      weight="bold", size="md")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px",
                 "contents": [_text(intro, size="sm", color="#34495E")]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": buttons},
    }
    return FlexMessage(alt_text=header[:400],
                       contents=FlexContainer.from_dict(bubble))


# ---------------------------------------------------------------- 規則式解答
def _cat(summary: UserPolicySummary, category: str) -> Tuple[float, List[str]]:
    data = summary.coverage_by_category.get(category) or {}
    return float(data.get("numeric_sum") or 0), list(data.get("non_numeric_items") or [])


def _total_coverage(summary: UserPolicySummary) -> float:
    return sum(float(d.get("numeric_sum") or 0)
               for d in summary.coverage_by_category.values())


def _amount_line(category: str, amount: float, extras: List[str]) -> str:
    if amount > 0:
        line = f"• {category}保額合計 {format_wan(amount)}（{format_full(amount)}）"
    else:
        line = f"• {category}：查無固定保額紀錄"
    if extras:
        line += f"\n• 另含非固定保額項目：{'、'.join(extras)}（計畫別/日額需對照條款看給付上限）"
    return line


def rule_answer(code: str, summary: UserPolicySummary,
                db_policies: Optional[List[dict]] = None,
                today: Optional[date] = None) -> str:
    """無 Gemini 時的規則式解答：只引用摘要實際數字，不捏造。"""
    today = today or date.today()
    total = _total_coverage(summary)
    lines: List[str] = []

    if code == "gap":
        lines.append("🛡️ 保障缺口檢視要點")
        for category in summary.coverage_by_category:
            amount, extras = _cat(summary, category)
            share = f"，佔總保額 {amount / total * 100:.1f}%" if total > 0 and amount > 0 else ""
            lines.append(_amount_line(category, amount, extras) + share)
        zero = [c for c in summary.coverage_by_category
                if _cat(summary, c)[0] <= 0 and not _cat(summary, c)[1]]
        if zero:
            lines.append(f"• ⚠️ 尚無紀錄的類別：{'、'.join(zero)}，是優先確認的缺口")
        lines.append("• 下一步：先確認零紀錄/佔比最低的類別，是沒投保還是未建檔")
    elif code == "premium":
        annual = summary.estimated_annual_premium
        lines += [
            "💰 保費壓力檢視要點",
            f"• 推估總年繳保費約 {annual:,.0f} 元（平均每月約 {annual / 12:,.0f} 元）",
            f"• 已建檔 {summary.policy_count} 張保單，平均每張年繳約 "
            f"{annual / summary.policy_count:,.0f} 元" if summary.policy_count else
            "• 尚無保單筆數可計算平均",
            "• 系統沒有您的收入資料，無法直接判斷佔比；可自行對照：年繳保費 ÷ 年收入，"
            "若明顯高於一成，建議檢視保障是否重複或保額過高",
            "• 外幣保單以原幣換算、繳費期滿保單不計入時，推估可能與實際扣款不同",
        ]
    elif code == "medical":
        amount, extras = _cat(summary, "醫療險")
        lines += ["🏥 醫療險檢視要點", _amount_line("醫療險", amount, extras),
                  "• 醫療給付常分日額型與實支實付，固定保額合計不代表單次住院能領多少",
                  "• 下一步：確認是否有實支實付、雜費上限與手術給付方式，可直接問我條款細節"]
    elif code == "cancer":
        amount, extras = _cat(summary, "癌症 / 重大傷病")
        lines += ["🎗️ 癌症保障檢視要點", _amount_line("癌症 / 重大傷病", amount, extras),
                  "• 癌症保障常分一次給付與療程給付，合計保額需拆看給付條件",
                  "• 下一步：確認初次罹癌一次金、住院/手術/化放療給付與等待期"]
    elif code == "accident":
        amount, extras = _cat(summary, "意外險")
        lines += ["⚠️ 意外險檢視要點", _amount_line("意外險", amount, extras),
                  "• 意外險通常涵蓋意外身故、失能與傷害醫療，實際範圍依各保單條款定義",
                  "• 下一步：確認職業等級是否相符、傷害醫療實支上限與骨折給付"]
    elif code == "expiry":
        lines.append("📅 到期/繳費期滿檢視要點")
        if not db_policies:
            lines.append("• 資料庫尚無同步後的保單日期資料，請先輸入「同步保單」再查一次")
        else:
            upcoming, paid_up = [], []
            for p in db_policies:
                label = f"{p.get('insurer_name', '')}「{p.get('product_name', '')}」"
                if p.get("paid_up"):
                    paid_up.append(label)
                expiry = p.get("expiry_date")
                if expiry:
                    days = (expiry - today).days
                    if days < 0:
                        upcoming.append(f"• {label} 已於 {expiry.isoformat()} 到期")
                    elif days <= 365:
                        upcoming.append(f"• {label} 將於 {expiry.isoformat()} 到期（約 {days} 天後）")
                billing = p.get("next_billing_date")
                if billing and 0 <= (billing - today).days <= 90:
                    upcoming.append(f"• {label} 下次繳費日約 {billing.isoformat()}")
            lines += upcoming or ["• 未來一年內查無到期保單，90 天內查無推算繳費日"]
            if paid_up:
                lines.append(f"• 已繳費期滿/減額繳清：{'、'.join(paid_up)}")
            lines.append("• 日期為依生效日與繳費年期推算，實際以保險公司通知為準")
    else:
        lines.append("這個問題我還沒準備好，請點選其他問題或直接輸入想問的條款問題。")

    lines.append(DISCLAIMER)
    return "\n".join(lines)


def answer_question(code: str, summary: UserPolicySummary,
                    db_policies: Optional[List[dict]] = None,
                    today: Optional[date] = None) -> str:
    """優先 Gemini 針對性解答；無金鑰/失敗 fallback 規則式模板。"""
    if not config.gemini_configured():
        return rule_answer(code, summary, db_policies, today)
    label = QUESTION_LABELS.get(code, code)
    facts = format_user_summary_text(summary)
    if db_policies:
        facts += "\n保單日期資料：\n" + "\n".join(
            f"- {p.get('insurer_name', '')}「{p.get('product_name', '')}」"
            f" 狀態 {p.get('policy_status', '')}"
            f" 下次繳費 {p.get('next_billing_date') or '無'}"
            f" 到期 {p.get('expiry_date') or '無'}"
            f" 繳費期滿 {'是' if p.get('paid_up') else '否'}"
            for p in db_policies[:30])
    prompt = (
        "你是條理分明、客觀謹慎的保險健診助理。使用者點選了問題："
        f"「{label}」\n請只依以下保單數據回答，要點式條列 3～5 點，"
        "引用實際保額/保費數字，不得捏造數據中沒有的保單或金額；"
        "資料不足就明說缺什麼。不要給確定性的投保結論。\n"
        f"保單數據：\n{facts}\n"
        f"最後一行原樣附上：{DISCLAIMER}"
    )
    try:
        resp = config.generate_content(prompt)
        text = (resp.text or "").strip()
        if text:
            return text if DISCLAIMER in text else f"{text}\n{DISCLAIMER}"
    except Exception:
        logger.exception("健診引導問答 Gemini 失敗，改用規則式模板")
    return rule_answer(code, summary, db_policies, today)
