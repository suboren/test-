"""六分類意圖閘門（Lin 2026-12-17 規範 LINE_Bot.md）。

POLICY_COVERAGE / PRODUCT_TERMS / HUMAN_ADVISOR / CHITCHAT /
OUT_OF_SCOPE / UNCLEAR_INSURANCE / PRODUCT_MORE / PRODUCT_UNAVAILABLE；
只有 UNCLEAR_INSURANCE 跳三選一卡。商品追問（PRODUCT_MORE）與
未收錄公司/類別（PRODUCT_UNAVAILABLE）不可落入 OUT_OF_SCOPE。
明確關鍵字先規則命中不呼叫 LLM；只有保險相關但模糊才可呼叫
Gemini 分類，失敗/逾時/低信心一律退回規則分類，不卡住回覆。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

from app import personal_query
from app.text_utils import strip_number_prefix

POLICY_COVERAGE = "POLICY_COVERAGE"
PRODUCT_TERMS = "PRODUCT_TERMS"
HUMAN_ADVISOR = "HUMAN_ADVISOR"
CHITCHAT = "CHITCHAT"
OUT_OF_SCOPE = "OUT_OF_SCOPE"
UNCLEAR_INSURANCE = "UNCLEAR_INSURANCE"
PRODUCT_MORE = "PRODUCT_MORE"
PRODUCT_UNAVAILABLE = "PRODUCT_UNAVAILABLE"
# 上一輪商品卡片狀態（main 記錄，5 分鐘有效）
PRODUCT_MENU = "PRODUCT_MENU"
INTENTS = {POLICY_COVERAGE, PRODUCT_TERMS, HUMAN_ADVISOR,
           CHITCHAT, OUT_OF_SCOPE, UNCLEAR_INSURANCE,
           PRODUCT_MORE, PRODUCT_UNAVAILABLE}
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
    detail: str = ""  # PRODUCT_MORE: 類別 code(可逗號多個)；UNAVAILABLE: 公司/類別名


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


_MORE_KEYWORDS = ("其他", "還有", "更多", "全部", "別款", "別的", "別家",
                  "哪些", "只有這些", "只有這幾家", "還有嗎")
# 商品查詢資料庫以國泰/富邦為主；以下公司未收錄（新光僅 1 款精選手術條款）
_UNAVAILABLE_INSURERS = {
    "南山": "南山人壽", "凱基": "凱基人壽", "台灣人壽": "台灣人壽",
    "台壽": "台灣人壽", "全球人壽": "全球人壽", "三商美邦": "三商美邦人壽",
    "遠雄": "遠雄人壽", "安聯": "安聯人壽", "保誠": "保誠人壽",
    "宏泰": "宏泰人壽", "元大人壽": "元大人壽", "第一金人壽": "第一金人壽",
    "新光": "新光人壽",
}
_UNAVAILABLE_CATEGORIES = {
    "旅平": "旅遊平安險", "旅遊險": "旅遊平安險", "車險": "車險",
    "產險": "產險", "寵物險": "寵物險", "火險": "火險",
    "地震險": "地震險", "手機險": "手機險",
}
# 已收錄類別引導：問到要導向該類別，不可說未匯入
_GUIDE_CATEGORIES = (
    (("重大傷病", "重大疾病"), "medical"),
    (("意外險", "意外傷害", "意外"), "accident"),
    (("長照", "長期照顧", "失能"), "ltc"),
)
_PRODUCT_ASK_RE = re.compile(r"(有|查|看|找|商品|險|嗎|呢)")


def classify_product_followup(text: str, last_intent: Optional[str] = None,
                              last_category: Optional[str] = None
                              ) -> Optional[IntentResult]:
    """商品追問/未收錄快篩；非此類回 None 交回一般閘門。

    閒聊與天氣等無關句不攔截（即使剛看過商品卡）。
    個人保障句（我的/我有…保障）不攔截。
    """
    t = strip_number_prefix(text or "")
    if not t or t in _CHITCHAT_EXACT or _CHITCHAT_RE.match(t):
        return None
    compact = t.replace(" ", "").replace("　", "")
    possessive = ("我的" in t or "我有" in t) and any(
        w in t for w in ("保障", "保單", "賠", "額度"))
    if possessive:
        return None
    # 未收錄保險公司
    for alias, full in _UNAVAILABLE_INSURERS.items():
        if alias in t and _PRODUCT_ASK_RE.search(t):
            return IntentResult(PRODUCT_UNAVAILABLE, detail=full)
    # 未收錄類別
    for alias, label in _UNAVAILABLE_CATEGORIES.items():
        if alias in t and _PRODUCT_ASK_RE.search(t):
            return IntentResult(PRODUCT_UNAVAILABLE, detail=label)
    # 已收錄類別引導（有X嗎/可以查X嗎/查X商品）
    guides = [code for kws, code in _GUIDE_CATEGORIES
              if any(k in t for k in kws)]
    if guides and (last_intent == PRODUCT_MENU
                   or re.search(r"(有|查|看|找).{0,8}(嗎|呢|商品|險)", t)
                   or compact.startswith(("查", "看", "找"))):
        return IntentResult(PRODUCT_MORE, detail="guide:" + ",".join(guides))
    # 上一輪商品卡 + 短句追問
    if last_intent == PRODUCT_MENU and len(compact) <= 20 and any(
            k in compact for k in _MORE_KEYWORDS):
        return IntentResult(PRODUCT_MORE, detail=last_category or "")
    # 無狀態但明確問其他商品（完整句）
    if any(k in compact for k in ("其他款商品", "其他商品", "更多商品",
                                   "全部商品", "還有哪些商品", "還有其他商品")):
        return IntentResult(PRODUCT_MORE, detail=last_category or "")
    return None


def classify_by_rules(text: str, last_intent: Optional[str] = None,
                      last_category: Optional[str] = None) -> IntentResult:
    t = strip_number_prefix(text or "")
    if not t:
        return IntentResult(CHITCHAT, reply=chitchat_reply(t))
    if t in _CHITCHAT_EXACT or _CHITCHAT_RE.match(t):
        return IntentResult(CHITCHAT, reply=chitchat_reply(t))
    if _ADVISOR_RE.search(t):
        return IntentResult(HUMAN_ADVISOR)
    product = classify_product_followup(t, last_intent, last_category)
    if product:
        return product
    if personal_query.classify_personal_query(t):
        return IntentResult(POLICY_COVERAGE)
    if _TERMS_RE.search(t):
        return IntentResult(PRODUCT_TERMS)
    if personal_query.is_insurance_related(t):
        return IntentResult(UNCLEAR_INSURANCE, confidence=0.5)
    return IntentResult(OUT_OF_SCOPE, reply=OUT_OF_SCOPE_TEXT)


def classify_intent(text: str,
                    llm_classifier: Optional[Callable] = None,
                    last_intent: Optional[str] = None,
                    last_category: Optional[str] = None) -> IntentResult:
    """規則先行；只有 UNCLEAR（模糊保險）才呼叫 LLM 精煉分類。

    LLM 回傳 dict {intent, confidence, reply} 或 IntentResult；
    例外/格式錯誤/信心<0.7 → 退回規則結果（UNCLEAR 跳卡）。
    """
    rule = classify_by_rules(text, last_intent, last_category)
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
    return IntentResult(intent, conf, reply=reply[:500], source="llm",
                        detail=str(raw.get("detail", "") or "")
                        if isinstance(raw, dict) else "")
