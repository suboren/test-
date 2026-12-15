"""飛輪推播通知：Flex 卡片（R02/R04/R05/R07）+ R02 AI 開場白。

配色沿用理賠預審卡片（深藍 #1B4F72、綠 #117864、深灰藍 #2E4053）。

⚠️ LINE push 訊息額度：官方帳號免費方案每月 200 則 push（reply 不計）。
飛輪通知（notify_agent/send_user）都走 push，量大時需升級方案或改用 reply；
規則冷卻時間（cooldown）已限制同一使用者重複觸發頻率。
"""
import json
import logging
from typing import Optional, Tuple

from linebot.v3.messaging import FlexContainer, FlexMessage

from app import config

logger = logging.getLogger(__name__)


def _flex(alt: str, bubble: dict) -> FlexMessage:
    return FlexMessage(alt_text=alt[:400], contents=FlexContainer.from_dict(bubble))


def _text(t: str, **kw) -> dict:
    d = {"type": "text", "text": str(t)[:2000], "wrap": True}
    d.update(kw)
    return d


def _card(alt: str, header: str, color: str, body_lines, buttons=None) -> FlexMessage:
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": color,
                   "paddingAll": "16px",
                   "contents": [_text(header, color="#FFFFFF", weight="bold", size="lg")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "16px",
                 "contents": body_lines},
    }
    if buttons:
        bubble["footer"] = {"type": "box", "layout": "vertical", "spacing": "sm",
                            "paddingAll": "12px", "contents": buttons}
    return _flex(alt, bubble)


def _msg_button(label: str, text: str, color: Optional[str] = None) -> dict:
    b = {"type": "button", "style": "primary" if color else "secondary", "height": "sm",
         "action": {"type": "message", "label": label[:40], "text": text}}
    if color:
        b["color"] = color
    return b


def build_agent_alert_card(title: str, body: str, icebreaker: str = "",
                           gap_summary: str = "") -> FlexMessage:
    """R02 高意願商機通知顧問（含 AI 開場白與保障缺口摘要）。"""
    lines = [_text(body, size="sm", color="#2C3E50")]
    if icebreaker:
        lines += [
            _text("💬 建議開場白", weight="bold", size="sm", color="#1B4F72", margin="md"),
            {"type": "box", "layout": "vertical", "backgroundColor": "#F4F8FB",
             "cornerRadius": "8px", "paddingAll": "12px",
             "contents": [_text(icebreaker, size="sm", color="#1F618D")]},
        ]
    if gap_summary:
        lines += [
            _text("🛡️ 保障缺口摘要", weight="bold", size="sm", color="#1B4F72", margin="md"),
            _text(gap_summary, size="sm", color="#34495E"),
        ]
    return _card(title, title, "#1B4F72", lines)


def build_travel_card() -> FlexMessage:
    """R04 旅平險卡位。"""
    return _card(
        "✈️ 出國前別忘了旅平險", "✈️ 旅平險小提醒", "#117864",
        [_text("偵測到您在詢問旅遊相關保障，目前系統中尚無有效的旅平險紀錄。", size="sm", color="#2C3E50"),
         _text("出國前投保旅平險，可涵蓋海外突發疾病、班機延誤與行李遺失。需要我幫您試算保障與保費嗎？",
               size="sm", color="#34495E")],
        [_msg_button("幫我試算旅平險", "旅平險試算", "#117864")])


def build_billing_reminder_card(insurer: str, product: str, what: str,
                                due_date: str = "") -> FlexMessage:
    """R05 繳費/續保預警。"""
    lines = [
        _text(f"{insurer}「{product}」", weight="bold", size="md", color="#2C3E50"),
        _text(f"{what}日將至" + (f"（{due_date}）" if due_date else "") + "，請留意繳費通知，避免保單失效。",
              size="sm", color="#34495E"),
    ]
    return _card(f"⏰ {what}提醒：{insurer}{product}", f"⏰ {what}提醒", "#2E4053", lines,
                 [_msg_button("查看我的保單健診", "保單健診", "#2E4053")])


def build_reactivation_card() -> FlexMessage:
    """R07 沉睡客戶喚醒。"""
    return _card(
        "👋 好久不見，來做一次保單健診吧", "👋 好久不見", "#1B4F72",
        [_text("最近有新的保障需求，或想確認現有保單是否足夠嗎？", size="sm", color="#2C3E50"),
         _text("輸入「保單健診」即可查看您的保障摘要與 AI 建議。", size="sm", color="#34495E")],
        [_msg_button("立即保單健診", "保單健診", "#1F618D"),
         _msg_button("就醫前理賠預審", "理賠預審")])


def build_flex_for_action(action: dict) -> Optional[FlexMessage]:
    """依飛輪 action 的 flex 欄位建卡；未知種類回 None（走純文字）。"""
    flex = action.get("flex") or {}
    kind = flex.get("kind")
    try:
        if kind == "r02_agent_alert":
            return build_agent_alert_card(
                flex.get("title") or "🔥 高意願商機警報",
                action.get("text", ""),
                icebreaker=action.get("icebreaker", ""),
                gap_summary=action.get("gap_summary", ""))
        if kind == "r04_travel":
            return build_travel_card()
        if kind == "r05_billing":
            return build_billing_reminder_card(
                flex.get("insurer", ""), flex.get("product", ""),
                flex.get("what", "保費繳納"), flex.get("due_date", ""))
        if kind == "r07_reactivation":
            return build_reactivation_card()
    except Exception:
        logger.exception("Flex 卡片建立失敗，改用純文字")
    return None


# ---------------------------------------------------------------- R02 AI 開場白
_FALLBACK_ICEBREAKER = "您好，我是您的專屬保險顧問，看到您剛整理了保單資料，想跟您確認目前的保障是否符合需求，方便聊聊嗎？"
_FALLBACK_GAP = "尚無足夠保單資料判斷缺口，建議先完成保單健診再評估醫療、癌症與意外保障。"


def generate_icebreaker(event_type: str, lead_score: int,
                       policy_summary: str = "") -> Tuple[str, str]:
    """R02 觸發時才呼叫 Gemini 產生開場白+缺口摘要；失敗回模板，不擋通知。"""
    if not config.gemini_configured():
        return _FALLBACK_ICEBREAKER, _FALLBACK_GAP
    action_desc = "上傳保單照片建檔" if event_type == "ocr_uploaded" else "完成保單健診試算"
    prompt = (
        "你是保險顧問助理。客戶剛" + action_desc + f"，意願分數 {lead_score}。\n"
        "依客戶保單摘要，產生給顧問用的開場白與保障缺口摘要。只輸出 JSON："
        "{\"icebreaker\":\"一句自然、不推銷的開場白（60字內）\","
        "\"gap_summary\":\"保障缺口摘要（80字內）\"}\n"
        "規則：不得捏造摘要中沒有的保單；資料不足時缺口摘要寫需先健診確認。\n"
        f"保單摘要：{policy_summary or '（無建檔資料）'}"
    )
    try:
        from google.genai import types
        resp = config.generate_content(
            prompt, config=types.GenerateContentConfig(
                temperature=0.4, response_mime_type="application/json"))
        data = json.loads(resp.text)
        ice = str(data.get("icebreaker") or "").strip()[:200]
        gap = str(data.get("gap_summary") or "").strip()[:300]
        return ice or _FALLBACK_ICEBREAKER, gap or _FALLBACK_GAP
    except Exception:
        logger.exception("R02 AI 開場白產生失敗，改用模板")
        return _FALLBACK_ICEBREAKER, _FALLBACK_GAP
