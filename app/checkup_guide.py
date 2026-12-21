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

from app import config, plain_reply
from app.checkup_benchmarks import (
    ACCIDENT_BENCHMARK, BENCHMARK_TEXT, CANCER_BENCHMARK, MANY_POLICIES,
    MEDICAL_BENCHMARK, life_verdict, rank_problems, verdict)
from app.checkup_chart import format_full, format_wan
from app.checkup_evidence import (
    all_evidence_text, evidence_lines, evidence_prompt_text,
    gap_formula_line, life_years_line)
from app.policy_analytics import UserPolicySummary, format_user_summary_text

logger = logging.getLogger(__name__)

DISCLAIMER = "※ 這是依建檔數字粗估，僅供參考；實際以保單條款為準。"

QUESTIONS: List[Tuple[str, str]] = [
    ("gap", "我的保障缺口在哪？"),
    ("premium", "保費會不會太高？"),
    ("medical", "醫療險夠不夠？"),
    ("cancer", "癌症保障夠嗎？"),
    ("expiry", "哪些保單快到期/繳費期滿？"),
    ("accident", "意外險涵蓋什麼？"),
    ("evidence", "為什麼需要這個額度？"),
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


def build_question_card(asked: Optional[Set[str]] = None,
                        include_detail: bool = False) -> FlexMessage:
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
    if include_detail:
        buttons = plain_reply.detail_buttons("checkup") + buttons
    buttons.append(_postback_button("👨‍💼 找顧問討論", "action=contact_advisor",
                                    "#1B4F72"))
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical",
                   "backgroundColor": "#2E4053", "paddingAll": "16px",
                   "contents": [_text(header, color="#FFFFFF",
                                      weight="bold", size="md")]},
        # 按鈕緊接說明文字放 body（不用 footer 釘底）：與高圖表卡同列時
        # 不會在中間留大片空白（Lin 2026-12-21 截圖）。
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px",
                 "contents": [_text(intro, size="sm", color="#34495E"),
                              {"type": "separator", "margin": "md"}]
                 + buttons},
    }
    msg = FlexMessage(alt_text=header[:400],
                      contents=FlexContainer.from_dict(bubble))
    # 獨立一則送出（同輪 reply 內），不與圖表卡合成等高 carousel。
    object.__setattr__(msg, "keep_separate", True)  # pydantic 模型需繞過欄位檢查
    return msg


# ---------------------------------------------------------------- 規則式解答
# 風格：直接判斷（不足/僅達下限/相對充足），引用實際數字對照基準，
# 禁止「需確認/建議檢視/視情況」式空泛結論。
def _cat(summary: UserPolicySummary, category: str) -> Tuple[float, List[str]]:
    data = summary.coverage_by_category.get(category) or {}
    return float(data.get("numeric_sum") or 0), list(data.get("non_numeric_items") or [])


def _total_coverage(summary: UserPolicySummary) -> float:
    return sum(float(d.get("numeric_sum") or 0)
               for d in summary.coverage_by_category.values())


def _extras_note(extras: List[str]) -> Optional[str]:
    if not extras:
        return None
    return (f"• 資料缺口：另有非固定保額項目（{'、'.join(extras)}）未換算成金額，"
            "實際給付上限不在上述數字內；傳保障明細照片給我，我就能把計畫別換算進來再判斷")


def _category_answer(title: str, category: str, benchmark, summary,
                     impact: str, next_step: str) -> List[str]:
    amount, extras = _cat(summary, category)
    lines = [title,
             f"• 結論：{category}固定保額 {format_wan(amount)}（{format_full(amount)}），"
             f"{verdict(amount, benchmark)}",
             gap_formula_line(category, amount, benchmark)]
    lines += evidence_lines(category)
    lines += [f"• 影響：{impact}",
              f"• 下一步：{next_step}"]
    note = _extras_note(extras)
    if note:
        lines.append(note)
    return lines


def rule_answer(code: str, summary: UserPolicySummary,
                db_policies: Optional[List[dict]] = None,
                today: Optional[date] = None) -> str:
    """無 Gemini 時的規則式解答：直接判斷、引用實際數字對照基準。"""
    today = today or date.today()
    total = _total_coverage(summary)
    lines: List[str] = []

    if code == "gap":
        lines.append("🛡️ 真正的問題（依嚴重度）")
        problems = rank_problems(summary.coverage_by_category,
                                 summary.policy_count,
                                 summary.estimated_annual_premium)[:3]
        if not problems:
            lines.append("• 結論：各類保額都達到一般基準上限，沒有明顯缺口")
        for i, (_, label) in enumerate(problems, 1):
            lines.append(f"{i}. {label}")
        for category in summary.coverage_by_category:
            amount, extras = _cat(summary, category)
            share = (f"，佔總保額 {amount / total * 100:.1f}%"
                     if total > 0 and amount > 0 else "")
            lines.append(f"• {category} {format_wan(amount)}"
                         f"（{format_full(amount)}）{share}")
            bench = {"醫療險": MEDICAL_BENCHMARK,
                     "癌症 / 重大傷病": CANCER_BENCHMARK,
                     "意外險": ACCIDENT_BENCHMARK}.get(category)
            if bench:
                lines.append(gap_formula_line(category, amount, bench))
            if category == "壽險 / 儲蓄":
                lines.append(life_years_line(amount))
            note = _extras_note(extras)
            if note:
                lines.append(note)
        zero = [c for c in summary.coverage_by_category
                if _cat(summary, c)[0] <= 0 and not _cat(summary, c)[1]]
        if zero:
            lines.append(f"• 結論：{'、'.join(zero)}完全沒有紀錄，是缺口不是「未確認」；"
                         "若其實有投保，傳保單照片建檔後我再重算")
        lines.append("• 下一步：先補上面第 1 個問題的保障類型，其餘依序處理")
    elif code == "premium":
        annual = summary.estimated_annual_premium
        count = summary.policy_count
        lines.append("💰 保費結論")
        lines.append(f"• 推估總年繳 {annual:,.0f} 元，平均每月 {annual / 12:,.0f} 元")
        if count:
            lines.append(f"• {count} 張保單平均每張年繳 {annual / count:,.0f} 元")
        if count >= MANY_POLICIES:
            lines.append(f"• 結論：{count} 張保單過多、保障分散，保費花在很多小額保單上，"
                         "單張效益低；問題不在總額，在結構")
            lines.append("• 下一步：先盤點重複類別，停效/繳費期滿的先剔除，再談加保")
        # 無收入資料：用具體情境算術，不用模糊話帶過
        for income in (600_000, 1_000_000):
            ratio = annual / income * 100
            judge = "超過一成參考上限，保費壓力偏高" if ratio > 10 else "在一成參考上限內"
            lines.append(f"• 以年收入 {income / 10000:.0f} 萬元計，年繳佔 {ratio:.1f}%，{judge}")
        lines.append("• 資料缺口：我沒有您的年收入與家庭支出，告訴我年收入區間，"
                     "我就能直接判斷保費佔比是否過高")
    elif code == "medical":
        lines = _category_answer(
            "🏥 醫療險結論", "醫療險", MEDICAL_BENCHMARK, summary,
            "一次住院自費雜費就可能吃掉大半額度，實支不足的部分要自己付",
            "補實支實付型醫療，雜費限額拉到 20～30 萬元區間")
    elif code == "cancer":
        lines = _category_answer(
            "🎗️ 癌症保障結論", "癌症 / 重大傷病", CANCER_BENCHMARK, summary,
            "癌症治療與收入中斷同時發生，一次金不足就要動用存款",
            "一次金補到 100～200 萬元區間，再看療程給付")
    elif code == "accident":
        lines = _category_answer(
            "⚠️ 意外險結論", "意外險", ACCIDENT_BENCHMARK, summary,
            "意外身故/失能是低機率高衝擊，額度不足直接影響家庭現金流",
            "意外身故/失能補到 100～200 萬元區間，傷害醫療實支另計")
    elif code == "expiry":
        lines.append("📅 到期/繳費期滿結論")
        if not db_policies:
            lines.append("• 資料缺口：資料庫沒有同步後的保單日期，我無法判斷哪張快到期；"
                         "先輸入「同步保單」，同步完我就能直接列出到期與繳費日")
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
                        upcoming.append(f"• {label} 已於 {expiry.isoformat()} 到期，保障已結束")
                    elif days <= 365:
                        upcoming.append(f"• {label} 將於 {expiry.isoformat()} 到期"
                                        f"（約 {days} 天後），到期後保障歸零")
                billing = p.get("next_billing_date")
                if billing and 0 <= (billing - today).days <= 90:
                    upcoming.append(f"• {label} 下次繳費日約 {billing.isoformat()}")
            lines += upcoming or ["• 結論：未來一年內沒有保單到期，90 天內沒有推算繳費日"]
            if paid_up:
                lines.append(f"• 已繳費期滿/減額繳清：{'、'.join(paid_up)}，"
                             "這些不再繳費、保額通常已縮減，健診數字要分開看")
            lines.append("• 日期依生效日與繳費年期推算，實際以保險公司通知為準")
    elif code == "evidence":
        lines.append(all_evidence_text())
        for category, bench in (("醫療險", MEDICAL_BENCHMARK),
                                ("癌症 / 重大傷病", CANCER_BENCHMARK),
                                ("意外險", ACCIDENT_BENCHMARK)):
            amount, _ = _cat(summary, category)
            lines.append(gap_formula_line(category, amount, bench))
        life_amount, _ = _cat(summary, "壽險 / 儲蓄")
        lines.append(life_years_line(life_amount))
    else:
        lines.append("這個問題我還沒準備好，請點選其他問題或直接輸入想問的條款問題。")

    lines.append(DISCLAIMER)
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def short_answer(code: str, summary: UserPolicySummary,
                 db_policies: Optional[List[dict]] = None,
                 today: Optional[date] = None) -> str:
    """第一層短結論：圖示+狀態燈+大數字方向，每點一行。"""
    today = today or date.today()
    if code in ("medical", "cancer", "accident"):
        category, bench, icon, next_step = {
            "medical": ("醫療險", MEDICAL_BENCHMARK, "🏥",
                        "補住院自費收據核銷，額度拉到 20～30 萬。"),
            "cancer": ("癌症 / 重大傷病", CANCER_BENCHMARK, "🎗️",
                       "一次給一筆錢補到 100～200 萬。"),
            "accident": ("意外險", ACCIDENT_BENCHMARK, "⚠️",
                         "意外身故/失能補到 100～200 萬。"),
        }[code]
        amount, extras = _cat(summary, category)
        light, label, _ = plain_reply.status_light(amount / bench[1])
        gap = max(bench[0] - amount, 0)
        lines = [f"{light} {icon} {category}：{label}",
                 f"現在有 {format_wan(amount)}，至少要有 {bench[0] // 10000} 萬。"]
        lines.append(f"還差 {plain_reply.money_wan(gap)}。" if gap
                     else "已經夠了，不用急著加買。")
        if extras:
            lines.append("📄 另有沒換算成金額的保障，傳明細照片我再算準。")
        lines.append(f"👉 下一步：{next_step}")
        lines.append("👇 點「看為什麼」看數字依據。")
        return plain_reply.short_text("\n".join(lines))
    if code == "premium":
        annual = summary.estimated_annual_premium
        lines = ["💰 保費先看結論",
                 f"一年約 {annual:,.0f} 元，平均每月 {annual / 12:,.0f} 元。"]
        if summary.policy_count >= MANY_POLICIES:
            lines.append(f"🟡 {summary.policy_count} 張保單偏多，錢花得比較分散。")
            lines.append("👉 先找重複買的，不要急著再加買。")
        else:
            lines.append("🟢 張數不算多，再看保障夠不夠。")
        lines.append("👇 點「看為什麼」看收入比例算法。")
        return plain_reply.short_text("\n".join(lines))
    if code == "gap":
        problems = rank_problems(summary.coverage_by_category,
                                 summary.policy_count,
                                 summary.estimated_annual_premium)[:3]
        lines = ["🛡️ 先看結論：最要先處理的"]
        if not problems:
            lines.append("🟢 主要保障都夠了，沒有明顯缺口。")
        for i, (_, label) in enumerate(problems, 1):
            lines.append(f"{'🔴' if i == 1 else '🟡'} {i}. {label}")
        lines.append("👇 點「看為什麼」看每類還差多少。")
        return plain_reply.short_text("\n".join(lines))
    if code == "evidence":
        return plain_reply.short_text(
            "📚 為什麼需要這個額度\n"
            "🏥 住院自費一次常是幾萬到幾十萬。\n"
            "🎗️ 癌症自費藥一年可能上百萬。\n"
            "👨‍👩‍👧 家人一年生活費約 89 萬（主計總處）。\n"
            "👇 點「看詳細說明」看完整數字和來源。")
    # expiry / 其他：取規則解答前幾行當短版
    full = rule_answer(code, summary, db_policies, today)
    full = "\n".join(ln for ln in full.splitlines() if DISCLAIMER not in ln)
    return plain_reply.short_text(full, max_lines=5)


def reason_answer(code: str, summary: UserPolicySummary,
                  db_policies: Optional[List[dict]] = None,
                  today: Optional[date] = None) -> str:
    """第二層：原因 + 數字依據（規則版，數字為準）。"""
    return rule_answer(code, summary, db_policies, today)


def detail_answer(code: str, summary: UserPolicySummary,
                  db_policies: Optional[List[dict]] = None,
                  today: Optional[date] = None) -> str:
    """第三層：完整算法、全部數字依據與來源。"""
    parts = [rule_answer(code, summary, db_policies, today),
             "", all_evidence_text()]
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(parts)))


def answer_question(code: str, summary: UserPolicySummary,
                    db_policies: Optional[List[dict]] = None,
                    today: Optional[date] = None) -> str:
    """第一層短結論：規則數字為準，Gemini 只補一句白話。

    不要模稜兩可；完整數字依據改點「看為什麼」/「看詳細說明」展開，
    不再把 Gemini 長文與規則長文同時送出。
    對照參考：{BENCHMARK_TEXT}（prompt 內含，見下方組裝）
    """
    short = short_answer(code, summary, db_policies, today)
    if not config.gemini_configured():
        return short
    label = QUESTION_LABELS.get(code, code)
    prompt = (
        "你是直接講重點的保險健診助理。使用者點選了問題："
        f"「{label}」\n"
        "不要模稜兩可，結論要明確。數字已由規則算好，"
        "你只能補一句白話提醒（具體下一步），嚴禁新增或重述金額，"
        "不要用術語（風險轉嫁、配置、門檻、基準下限），不得推薦特定公司/商品。\n"
        f"對照參考：{BENCHMARK_TEXT}\n"
        f"短結論（勿重述）：{short}\n"
        "只輸出 1 句話，45 字以內。")
    try:
        resp = config.generate_content(prompt)
        text = (resp.text or "").strip()
        sentence = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
        sentence = sentence.split("。")[0].strip()
        if sentence:
            merged = short + "\n💬 " + plain_reply.plainify(sentence)[:60] + "。"
            return plain_reply.short_text(merged, max_lines=7)
    except Exception:
        logger.exception("健診引導問答 Gemini 失敗，改用規則短結論")
    return short
