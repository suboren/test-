"""六分類意圖閘門（Lin 2026-12-17 規範 LINE_Bot.md）。

POLICY_COVERAGE / PRODUCT_TERMS / HUMAN_ADVISOR / CHITCHAT /
OUT_OF_SCOPE / UNCLEAR_INSURANCE；只有 UNCLEAR_INSURANCE 跳三選一卡。
明確關鍵字先規則命中不呼叫 LLM；只有保險相關但模糊才可呼叫
Gemini 分類，失敗/逾時/低信心一律退回規則分類，不卡住回覆。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

from app import personal_query

POLICY_COVERAGE = "POLICY_COVERAGE"
PRODUCT_TERMS = "PRODUCT_TERMS"
HUMAN_ADVISOR = "HUMAN_ADVISOR"
CHITCHAT = "CHITCHAT"
OUT_OF_SCOPE = "OUT_OF_SCOPE"
UNCLEAR_INSURANCE = "UNCLEAR_INSURANCE"
INTENTS = {POLICY_COVERAGE, PRODUCT_TERMS, HUMAN_ADVISOR,
           CHITCHAT, OUT_OF_SCOPE, UNCLEAR_INSURANCE}
CONFIDENCE_THRESHOLD = 0.7

_CHITCHAT_EXACT = {
    "哈囉", "早安", "午安", "晚安", "你好", "您好", "謝謝", "謝謝你",
    "感謝", "不客氣", "辛苦了", "哈哈", "哈哈哈", "我很開心", "好開心",
    "開心", "好棒", "太棒了", "好的", "好", "收到", "ok", "OK", "嗯",
    "嗯嗯", "了解", "知道了", "在嗎", "hello", "hi", "今天好熱",
    "好熱", "好冷", "累了", "好累",
}
_CHITCHAT_RE = re.compile(
    r"^(哈囉|早安|午安|晚安|你好|您好|謝謝(你|您)?|感謝|不客氣|辛苦了|"
    r"哈+|我(很|好|超)?開心|好棒|太棒了|好的?|收到|ok|嗯+|了解|知道了|"
    r"在嗎|hello|hi|今天好[熱冷]|好[熱冷累])[\s!！。~～😊👍🙏]*$",
    re.IGNORECASE)
_ADVISOR_RE = re.compile(
    r"(找顧問|聯絡顧問|聯絡專人|轉真人|真人客服|找業務|業務員|專人協助|"
    r"找真人|人工客服)")
_TERMS_RE = re.compile(r"(條款|除外責任|等待期.*(條款|規定)|商品.*規定)")


@dataclass(frozen=True)
class IntentResult:
    intent: str
    confidence: float = 1.0
    reply: str = ""
    source: str = "rule"  # rule | llm | rule_fallback


def chitchat_reply(text: str) -> str:
    t = (text or "").strip()
    if "開心" in t or "好棒" in t or "太棒" in t:
        return "聽起來今天心情很棒！如果有保單保障或商品條款想查，隨時跟我說喔 😊"
    if t.startswith(("早安",)):
        return "早安！祝您今天順心 😊 有保單保障或商品條款想查，隨時跟我說喔。"
    if t.startswith(("晚安",)):
        return "晚安，好好休息 🌙 有保單問題明天再問我也可以喔。"
    if "謝謝" in t or "感謝" in t or "辛苦" in t:
        return "不客氣，很高興幫上忙 😊 有其他保單問題隨時跟我說喔。"
    if "熱" in t or "冷" in t or "累" in t:
        return "辛苦了，記得照顧好自己 😊 有保單保障或條款想查，隨時跟我說喔。"
    return "您好！我是保險助理 Carol 😊 有保單保障或商品條款想查，隨時跟我說喔。"


OUT_OF_SCOPE_TEXT = (
    "這方面我沒有資訊 🙏 目前我主要協助查詢個人保障與商品條款，"
    "若您有需要，也可以直接點選下方選單或輸入問題喔。")
COOLDOWN_TEXT = ("好的，我先不重複跳選單 😊 想查保障、條款或找顧問，"
                 "直接點上方卡片按鈕或下方選單就可以。")


def classify_by_rules(text: str) -> IntentResult:
    t = (text or "").strip()
    if not t:
        return IntentResult(CHITCHAT, reply=chitchat_reply(t))
    if t in _CHITCHAT_EXACT or _CHITCHAT_RE.match(t):
        return IntentResult(CHITCHAT, reply=chitchat_reply(t))
    if _ADVISOR_RE.search(t):
        return IntentResult(HUMAN_ADVISOR)
    if personal_query.classify_personal_query(t):
        return IntentResult(POLICY_COVERAGE)
    if _TERMS_RE.search(t):
        return IntentResult(PRODUCT_TERMS)
    if personal_query.is_insurance_related(t):
        return IntentResult(UNCLEAR_INSURANCE, confidence=0.5)
    return IntentResult(OUT_OF_SCOPE, reply=OUT_OF_SCOPE_TEXT)


def classify_intent(text: str,
                    llm_classifier: Optional[Callable] = None) -> IntentResult:
    """規則先行；只有 UNCLEAR（模糊保險）才呼叫 LLM 精煉分類。

    LLM 回傳 dict {intent, confidence, reply} 或 IntentResult；
    例外/格式錯誤/信心<0.7 → 退回規則結果（UNCLEAR 跳卡）。
    """
    rule = classify_by_rules(text)
    if rule.intent != UNCLEAR_INSURANCE or llm_classifier is None:
        return rule
    try:
        raw = llm_classifier(text)
    except Exception:
        return IntentResult(rule.intent, rule.confidence,
                            source="rule_fallback")
    if isinstance(raw, IntentResult):
        intent, conf, reply = raw.intent, raw.confidence, raw.reply
    elif isinstance(raw, dict):
        intent = str(raw.get("intent", ""))
        try:
            conf = float(raw.get("confidence", 0))
        except (TypeError, ValueError):
            conf = 0.0
        reply = str(raw.get("reply", "") or "")
    else:
        return IntentResult(rule.intent, rule.confidence,
                            source="rule_fallback")
    if intent not in INTENTS or conf < CONFIDENCE_THRESHOLD:
        return IntentResult(rule.intent, rule.confidence,
                            source="rule_fallback")
    if intent == CHITCHAT and not reply:
        reply = chitchat_reply(text)
    if intent == OUT_OF_SCOPE and not reply:
        reply = OUT_OF_SCOPE_TEXT
    return IntentResult(intent, conf, reply=reply[:500], source="llm")
