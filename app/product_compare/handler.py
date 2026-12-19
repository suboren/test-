"""v3 商品比較流程 handler（階段1-3合併）。

postback data 一律 action=compare_* 前綴防撞；LIFF 不做（LIFF_URL=None）。
保費接 app.premium_rates 既有試算；白話範例數字程式算、Gemini 只改寫。
"""
from __future__ import annotations

import logging
import random
import threading
import time
from pathlib import Path

from linebot.v3.messaging import FlexContainer, FlexMessage, TextMessage

from .catalog import load_products, others_of_type, pick_for_scenario
from .claims import SCENARIOS, calculate
from .flex import (DISCLAIMER, ORDER_NOTE, claim_example_bubble,
                   comparison_message, critical_explain_bubble,
                   error_message, scenario_quick_reply)
from .models import TYPE_LABEL, ProductType
from .rephrase import safe_rephrase

logger = logging.getLogger("insurance-line-bot")
BASE_DIR = Path(__file__).resolve().parent.parent.parent
PRODUCTS, REJECTED = load_products(str(BASE_DIR / "data" / "compare_products.json"))
BY_ID = {p.product_id: p for p in PRODUCTS}
LIFF_URL = None  # 階段5再設定
AUDIT: list = []
SESSION_TTL = 30 * 60  # 30分鐘逾時重置（規格3.3）

_sessions: dict[str, dict] = {}
_lock = threading.Lock()

QUIZ = [
    ("你比較擔心哪一個？", [("醫藥費帳單", "bill"), ("請假沒收入", "income")]),
    ("你目前有公司團保或其他醫療險嗎？",
     [("有", "has"), ("沒有", "none"), ("不清楚", "unknown")]),
    ("你最在意哪一個？", [("每年保費低", "cheap"), ("保障到老", "lifelong")]),
]


def _session(user_key: str) -> dict:
    now = time.time()
    with _lock:
        s = _sessions.get(user_key)
        if not s or now - s.get("ts", 0) > SESSION_TTL:
            s = {"ts": now, "stack": [], "type": None, "picks": [],
                 "quiz": [], "premium": {}}
            _sessions[user_key] = s
        s["ts"] = now
        return s


def reset_session(user_key: str) -> None:
    with _lock:
        _sessions.pop(user_key, None)


def to_line(msg: dict):
    if msg["type"] == "flex":
        return FlexMessage(alt_text=msg["altText"],
                           contents=FlexContainer.from_dict(msg["contents"]))
    if msg["type"] == "bubble":
        return FlexMessage(alt_text="商品比較",
                           contents=FlexContainer.from_dict(msg))
    return TextMessage.from_dict(msg)


def entry_messages(user_key: str) -> list:
    """商品查詢入口：先需求情境，不再倒57款清單（P3）。"""
    s = _session(user_key)
    s["stack"] = []
    return [to_line(scenario_quick_reply())]


def _qr(text: str, choices: list[tuple[str, str]]) -> dict:
    return {"type": "text", "text": text, "quickReply": {"items": [
        {"type": "action", "action": {
            "type": "postback", "label": label[:20], "data": data,
            "displayText": label}} for label, data in choices]}}


def _compare_messages(s: dict, ptype: ProductType, picks=None,
                      intro: str = "") -> list:
    picks = picks if picks is not None else pick_for_scenario(
        PRODUCTS, ptype, rng=random.Random())
    s["type"] = ptype.value
    s["picks"] = [p.product_id for p in picks]
    msg = comparison_message(picks, liff_url=LIFF_URL)
    note = ORDER_NOTE if len(picks) > 1 else (
        "目前只收錄 1 款，無法並排比較。" if picks else "")
    head = "\n".join(x for x in [intro, note, DISCLAIMER] if x)
    out = [TextMessage(text=head)] if head else []
    out.append(to_line(msg))
    return out


def _quiz_result(answers: list[str]):
    """三題答案→類型+為什麼（只分類，不收集健康狀況）。"""
    if answers and answers[0] == "income":
        return ProductType.DAILY_HOSPITAL, (
            "你擔心的是請假沒收入，所以帶你看「住院日額」："
            "住院一天給一筆固定金額，補貼收入中斷。")
    extra = ""
    if len(answers) > 1 and answers[1] == "has":
        extra = "你已有團保或其他醫療險，實支實付要注意各家理賠上限與收據正副本規定。"
    if len(answers) > 2 and answers[2] == "lifelong":
        extra += "你在意保障到老，比較時留意「繳費與續保」欄：終身型不用面對續保，一年期要看是否保證續保。"
    return ProductType.REIMBURSEMENT, (
        "你擔心的是醫藥費帳單，所以帶你看「實支實付」："
        "收據內花多少賠多少、各項有上限。" + extra)


def _gemini_llm():
    """用專案現有 client/model 設定（app.config.generate_content），勿寫死。"""
    from app import config
    if not config.os.getenv("GEMINI_API_KEY"):
        return None

    def _call(prompt: str) -> str:
        resp = config.generate_content(prompt, deidentify=False)
        return resp.text or ""
    return _call


def _premium_messages(s: dict, params: dict) -> list:
    from app import premium_rates
    pid = params.get("id", [""])[0] or s["premium"].get("id", "")
    p = BY_ID.get(pid)
    if not p:
        return entry_messages_key(s)
    if "band" not in params:
        s["premium"] = {"id": pid}
        return [to_line(_qr(
            f"看「{p.name}」參考保費，先選你的年齡區間（只用於當次試算）：",
            [(b, f"action=compare_premium&id={pid}&band={b}")
             for b in ("20-29", "30-39", "40-49", "50-59", "60+")]))]
    band = params["band"][0]
    if "gender" not in params:
        s["premium"] = {"id": pid, "band": band}
        return [to_line(_qr("再選性別（只用於當次試算，不寫入檔案）：", [
            ("女性", f"action=compare_premium&id={pid}&band={band}&gender=F"),
            ("男性", f"action=compare_premium&id={pid}&band={band}&gender=M")]))]
    gender = params["gender"][0]
    age = {"20-29": 25, "30-39": 35, "40-49": 45, "50-59": 55}.get(band, 62)
    q = premium_rates.quote(p.rate_product_id or pid, age, gender)
    glabel = "女性" if gender == "F" else "男性"
    if q["status"] == "ok" and q["rows"]:
        r = min(q["rows"], key=lambda x: x["annual_rate"])
        annual = premium_rates.convert_rate(
            r["annual_rate"], r["unit_basis"],
            "daily" if "DAILY" in r["unit_basis"] else "sum",
            1000 if "DAILY" in r["unit_basis"] else 1_000_000)
        basis = "每1,000元日額" if "DAILY" in r["unit_basis"] else \
            "每100萬元保額" if r["unit_basis"] != "PER_PLAN" else "整組計劃"
        text = (f"「{p.name}」參考保費\n約 NT$ {round(annual):,} / 年"
                f"（{band} 歲{glabel}，以 {age} 歲試算，{basis}，表定年繳未含折扣）\n"
                f"折合月繳參考約 NT$ {round(premium_rates.payment_amount(annual, 'monthly')):,}\n"
                + premium_rates.COMPLIANCE)
    elif q["status"] == "over_age":
        text = f"「{p.name}」已超過承保年齡上限（最高 {q.get('age_max')} 歲），無法試算。"
    else:
        band_range = {"20-29": (20, 29), "30-39": (30, 39),
                      "40-49": (40, 49), "50-59": (50, 59)}.get(band, (60, 120))
        ex = premium_rates.example_text(p.rate_product_id or pid,
                                        gender=gender, age_band=band_range)
        text = (f"「{p.name}」暫無官方費率表，需試算，請洽業務員或保險公司官網。"
                "（不顯示估計值）")
        if ex:
            text += "\n" + ex
        if p.official_quote_url:
            text += f"\n到官網試算：{p.official_quote_url}"
    _stale = premium_rates.stale_note(p.rate_product_id or pid)
    if _stale:
        text += "\n" + _stale
    return [to_line(_qr(text, [("回到比較", "action=compare_nav&to=compare"),
                               ("重新選擇", "action=compare_nav&to=menu")]))]


def entry_messages_key(s: dict) -> list:
    s["stack"] = []
    return [to_line(scenario_quick_reply())]


def handle(user_key: str, params: dict, llm="auto") -> list:
    """params: parse_qs 結果。回傳 LINE 訊息清單（一輪一包由 main 合併）。"""
    action = params.get("action", [""])[0]
    s = _session(user_key)
    try:
        if action == "compare_menu":
            return entry_messages(user_key)
        if action == "compare_nav":
            to = params.get("to", ["menu"])[0]
            if to == "menu":
                return entry_messages(user_key)
            if to == "other":
                from app import product_catalog
                return [product_catalog.build_category_card()]
            if to == "compare" and s.get("type"):
                picks = [BY_ID[i] for i in s["picks"] if i in BY_ID]
                return _compare_messages(s, ProductType(s["type"]), picks)
            if to == "back":
                prev = s["stack"].pop() if s["stack"] else "menu"
                if prev == "compare" and s.get("type"):
                    picks = [BY_ID[i] for i in s["picks"] if i in BY_ID]
                    return _compare_messages(s, ProductType(s["type"]), picks)
                if prev == "critical":
                    return [to_line(critical_explain_bubble())]
                return entry_messages(user_key)
            return entry_messages(user_key)
        if action == "compare_scenario":
            sc = params.get("sc", [""])[0]
            if sc == "other":
                from app import product_catalog
                return [product_catalog.build_category_card()]
            if sc == "critical":
                s["stack"].append("menu")
                return [to_line(critical_explain_bubble())]
            if sc == "unsure":
                s["quiz"] = []
                q, choices = QUIZ[0]
                return [to_line(_qr("幫你分辨，先回答 3 題（不問健康狀況）：\n" + q,
                                    [(l, f"action=compare_quiz&a={a}")
                                     for l, a in choices]))]
            if sc in {t.value for t in ProductType}:
                s["stack"].append("menu")
                return _compare_messages(s, ProductType(sc))
            return entry_messages(user_key)
        if action == "compare_quiz":
            s["quiz"].append(params.get("a", [""])[0])
            if len(s["quiz"]) < len(QUIZ):
                q, choices = QUIZ[len(s["quiz"])]
                return [to_line(_qr(q, [(l, f"action=compare_quiz&a={a}")
                                        for l, a in choices]))]
            ptype, why = _quiz_result(s["quiz"])
            s["stack"].append("menu")
            return _compare_messages(s, ptype, intro=why)
        if action == "compare_claim":
            p = BY_ID.get(params.get("id", [""])[0])
            if not p:
                return entry_messages(user_key)
            s["stack"].append("compare")
            use_llm = _gemini_llm() if llm == "auto" else llm
            texts = []
            for scenario in SCENARIOS[p.type]:  # 日額含5天/15天雙情境
                texts.append(safe_rephrase(
                    calculate(p, scenario), use_llm, AUDIT))
            bubble = claim_example_bubble(p, "\n\n".join(texts))
            return [to_line(bubble)]
        if action == "compare_swap":
            p = BY_ID.get(params.get("id", [""])[0])
            if not p:
                return entry_messages(user_key)
            s["stack"].append("compare")
            others = others_of_type(PRODUCTS, p.type, {p.product_id},
                                    page_size=10)
            if not others:
                return [to_line(_qr(
                    f"同類型（{TYPE_LABEL[p.type]}）目前沒有其他已審核商品可換。"
                    "312 款商品可在「其他類型」瀏覽查詢。", [
                        ("回到比較", "action=compare_nav&to=compare"),
                        ("其他類型", "action=compare_nav&to=other"),
                        ("重新選擇", "action=compare_nav&to=menu")]))]
            lines = [f"挑另一款{TYPE_LABEL[p.type]}來比（最多列 10 款）："]
            choices = []
            for o in others[:10]:
                lines.append(f"• {o.insurer} {o.name}")
                choices.append((o.name[:20],
                                f"action=compare_pick&id={o.product_id}"
                                f"&replace={p.product_id}"))
            choices += [("上一步", "action=compare_nav&to=back"),
                        ("重新選擇", "action=compare_nav&to=menu")]
            return [to_line(_qr("\n".join(lines), choices[:13]))]
        if action == "compare_pick":
            new = BY_ID.get(params.get("id", [""])[0])
            if not new:
                return entry_messages(user_key)
            picks = [BY_ID[i] for i in s["picks"] if i in BY_ID]
            replace = params.get("replace", [""])[0]
            picks = [new if p.product_id == replace else p for p in picks]
            if new not in picks:
                picks = (picks + [new])[:3]
            # 同類型、每家1款
            seen, uniq = set(), []
            for p in picks:
                if p.insurer not in seen:
                    seen.add(p.insurer)
                    uniq.append(p)
            return _compare_messages(s, new.type, uniq)
        if action == "compare_premium":
            return _premium_messages(s, params)
        if action == "compare_user_premium":
            p = BY_ID.get(params.get("id", [""])[0])
            if not p:
                return entry_messages(user_key)
            s["awaiting_user_premium"] = p.product_id
            return [TextMessage(text=(
                f"請輸入業務員報給你的「{p.name}」年繳金額（只要數字，"
                "例如 23500）。只用於當次並排顯示、不會儲存，"
                "也不要傳建議書照片，避免姓名等個資。"))]
        return entry_messages(user_key)
    except Exception:
        logger.exception("compare handler failed")
        return [to_line(error_message())]


def user_premium_text(user_key: str, text: str):
    """方案4-B：使用者自行輸入金額並排顯示；只用當次、不儲存、不收照片。"""
    import re as _re
    s = _session(user_key)
    pid = s.get("awaiting_user_premium")
    if not pid:
        return None
    m = _re.search(r"([\d,]{3,})", text or "")
    if not m:
        return [TextMessage(text="請直接輸入業務員報的年繳金額數字（例如 23500），"
                                 "不要傳建議書照片，避免個資。")]
    amount = int(m.group(1).replace(",", ""))
    s.pop("awaiting_user_premium", None)  # 金額不寫入 session/DB
    p = BY_ID.get(pid)
    name = p.name if p else pid
    picks = [BY_ID[i] for i in s.get("picks", []) if i in BY_ID]
    lines = [f"「{name}」年繳 NT$ {amount:,}（使用者自行輸入，非官方費率，僅供當次並排比較）"]
    for o in picks:
        if o.product_id != pid:
            lines.append(f"「{o.name}」參考保費：點卡片「看我的參考保費」試算，"
                         "或同樣自行輸入業務員報價。")
    lines.append(DISCLAIMER)
    return [to_line(_qr("\n".join(lines), [
        ("回到比較", "action=compare_nav&to=compare"),
        ("重新選擇", "action=compare_nav&to=menu")]))]
