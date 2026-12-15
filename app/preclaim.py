"""就醫前理賠預審（規格 module_2）：對話狀態機 + Flex 卡片。

流程：觸發關鍵字 → 選情境 → 描述治療計畫 → AI 初步試算卡 + 免責聲明
→ 診斷書重點翻譯卡 → 就醫行動清單卡。
無資料庫版本：狀態存記憶體（TTL 30 分鐘），事件以諮詢需求形式記錄。
"""
import json
import logging
import threading
import time
from typing import Dict, Optional

from linebot.v3.messaging import FlexContainer, FlexMessage

from app import config

logger = logging.getLogger(__name__)

SESSION_TTL_SECONDS = 30 * 60
TRIGGER_KEYWORDS = ("理賠預審", "手術理賠", "住院預審", "就醫前預審")
SCENARIOS = ["住院＋手術", "門診手術/處置", "自費醫材/新式療法", "其他疾病/意外"]

DISCLAIMER = (
    "⚠️ 重要提醒與免責聲明\n"
    "1. 本預審結果係依您提供的資訊與既有條款摘要進行初步試算與重點提示，非正式理賠核定；"
    "實際理賠金額與准駁，仍須依保險公司收到完整文件後的保單條款約定、等待期/既往症/除外責任規定及核保/理賠審核結果為準。\n"
    "2. 診斷證明書內容應由主治醫師依實際醫療專業與病情據實開立，切勿要求開立不實內容。"
)

INTRO = (
    "醫療理賠最怕「術後才發現條款不符」或「診斷書少寫關鍵字」。\n"
    "就醫前先讓我幫您做理賠預審＋診斷書重點提醒吧！\n\n"
    "請先告訴我您預計的就醫情境（可點選下方按鈕或直接用文字描述）："
)

GENERIC_POINTS = [
    "雜費/自費限額：實支實付醫療雜費額度為主要給付來源，需留意單次或同次住院限額上限。",
    "手術認定：需確認該手術是否列於保單手術表或符合「住院/門診手術」條款定義。",
    "單據規定：若有多張保單，請先確認各家對「收據正本／副本」之受理規定。",
]


class PreclaimSessionStore:
    def __init__(self, ttl_seconds: int = SESSION_TTL_SECONDS):
        self.ttl = ttl_seconds
        self._sessions: Dict[str, dict] = {}
        self._lock = threading.Lock()

    def start(self, user_key: str) -> None:
        with self._lock:
            self._sessions[user_key] = {"state": "awaiting_scenario", "expires": time.time() + self.ttl}

    def get(self, user_key: str) -> Optional[dict]:
        with self._lock:
            s = self._sessions.get(user_key)
            if not s or s["expires"] <= time.time():
                self._sessions.pop(user_key, None)
                return None
            return s

    def update(self, user_key: str, **kw) -> None:
        with self._lock:
            s = self._sessions.get(user_key)
            if s:
                s.update(kw)
                s["expires"] = time.time() + self.ttl

    def clear(self, user_key: str) -> None:
        with self._lock:
            self._sessions.pop(user_key, None)


sessions = PreclaimSessionStore()


def is_trigger(text: str) -> bool:
    return any(k in text for k in TRIGGER_KEYWORDS)


def _flex(alt: str, bubble: dict) -> FlexMessage:
    return FlexMessage(alt_text=alt, contents=FlexContainer.from_dict(bubble))


def _text(t: str, **kw) -> dict:
    d = {"type": "text", "text": t, "wrap": True}
    d.update(kw)
    return d


def _button(label: str, action: dict, style: str = "secondary", color: Optional[str] = None) -> dict:
    b = {"type": "button", "style": style, "height": "sm", "action": action}
    if color:
        b["color"] = color
    return b


def build_scenario_card() -> FlexMessage:
    buttons = [
        _button(s, {"type": "message", "label": s, "text": f"情境：{s}"},
                style="primary" if i == 0 else "secondary", color="#1F618D" if i == 0 else None)
        for i, s in enumerate(SCENARIOS)
    ]
    return _flex("就醫前理賠預審：選擇情境", {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#1B4F72", "paddingAll": "16px",
                   "contents": [_text("就醫前 AI 理賠預審", color="#FFFFFF", weight="bold", size="lg")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "16px",
                 "contents": [_text("請選擇就醫情境", weight="bold", size="sm", color="#2C3E50")] + buttons},
    })


def estimate_with_ai(scenario: str, detail: str, policy_summary: str = "",
                     coverage_text: str = "", rule_estimate: str = "",
                     rule_points: Optional[list] = None) -> dict:
    """回傳 {procedure, estimate, points[]}；AI 不可用時回規則試算版。

    estimate 一律以依保戶實際額度的規則試算（rule_estimate）為準，
    Gemini 只補重點提示且必須引用實際額度數字，不得自行捏造金額。
    """
    fallback = {"procedure": detail[:40],
                "estimate": rule_estimate or "需核對保單額度後估算",
                "points": rule_points or GENERIC_POINTS}
    if not config.gemini_configured():
        return fallback
    prompt = (
        "你是保險理賠預審助理。依使用者就醫情境與保戶實際保單額度，做初步試算與條款重點提示。\n"
        "只輸出 JSON：{\"procedure\":\"治療項目\",\"estimate\":\"照抄下方規則試算金額\","
        "\"points\":[\"重點1\",\"重點2\",\"重點3\"]}\n"
        "規則：estimate 必須照抄規則試算結果，不得改數字；points 必須引用保戶實際額度數字"
        "（實支限額/日額/手術定額/癌症或意外定額），不得捏造保單不存在的額度；"
        "無建檔額度時明說缺資料、引導上傳保單照片建檔，不得用條款段落猜金額；"
        "points 每點 60 字內，提醒等待期、手術認定、實支限額、收據正副本等實際相關事項。\n"
        f"情境：{scenario}\n治療計畫：{detail}\n"
        f"保戶實際額度與規則試算：\n{coverage_text or '（無建檔資料）'}\n"
        f"規則試算金額：{rule_estimate or '需核對保單額度後估算'}\n"
        f"保單摘要：{policy_summary or '（無建檔資料）'}"
    )
    try:
        from google.genai import types
        resp = config.generate_content(
            prompt, config=types.GenerateContentConfig(
                temperature=0.2, response_mime_type="application/json"))
        data = json.loads(resp.text)
        points = [str(p)[:120] for p in data.get("points", [])][:4] or GENERIC_POINTS
        return {"procedure": str(data.get("procedure") or detail[:40])[:60],
                # 金額以規則試算為準，AI 不得改數字
                "estimate": (rule_estimate or str(data.get("estimate") or fallback["estimate"]))[:60],
                "points": points}
    except Exception:
        logger.exception("理賠預審 AI 試算失敗，改用通用版")
        return fallback


def build_estimate_card(scenario: str, detail: str, est: dict) -> FlexMessage:
    points = [_text(f"• {p}", size="xs", color="#34495E") for p in est["points"]]
    return _flex("【就醫前理賠預審】初步試算與條款重點提示", {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#1B4F72", "paddingAll": "16px",
                   "contents": [
                       _text("就醫前 AI 理賠預審報告", color="#FFFFFF", weight="bold", size="lg"),
                       _text(f"情境：{scenario}・{est['procedure']}", color="#D6EAF8", size="xs", margin="xs"),
                   ]},
        "body": {"type": "box", "layout": "vertical", "spacing": "md", "paddingAll": "16px", "contents": [
            {"type": "box", "layout": "vertical", "backgroundColor": "#F4F8FB", "cornerRadius": "8px",
             "paddingAll": "12px", "contents": [
                 _text("初步預估可申請區間（僅供參考）", size="xs", color="#5D6D7E"),
                 _text(est["estimate"], size="xl", weight="bold", color="#1F618D", margin="xs"),
             ]},
            _text("條款與審核重點提示", weight="bold", size="sm", color="#2C3E50"),
            {"type": "box", "layout": "vertical", "spacing": "sm", "contents": points},
        ]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "12px", "contents": [
            _button("查看醫師診斷書重點翻譯",
                    {"type": "message", "label": "查看醫師診斷書重點翻譯", "text": "查看診斷書重點翻譯"},
                    style="primary", color="#1F618D"),
            _button("請顧問協助核對條款",
                    {"type": "postback", "label": "請顧問協助核對條款", "data": "action=ask_agent_preclaim"}),
        ]},
    })


def build_certificate_card(procedure: str = "") -> FlexMessage:
    items = [
        "1. 病名與 ICD/診斷描述：請醫師依實際病情載明完整診斷名稱。",
        "2. 處置／手術名稱：明確載明執行的手術或處置全名，避免僅寫簡稱。",
        "3. 住院起迄與病情摘要：確認入院、手術與出院日期正確，必要時註明臨床治療原因。",
    ]
    return _flex("【診斷書翻譯機】與主治醫師溝通確認重點", {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#117864", "paddingAll": "16px",
                   "contents": [
                       _text("診斷書重點翻譯機", color="#FFFFFF", weight="bold", size="lg"),
                       _text("把理賠條款語言翻譯成「醫療溝通重點」", color="#D1F2EB", size="xs", margin="xs"),
                   ]},
        "body": {"type": "box", "layout": "vertical", "spacing": "md", "paddingAll": "16px", "contents": [
            {"type": "box", "layout": "vertical", "backgroundColor": "#E8F8F5", "cornerRadius": "8px",
             "paddingAll": "12px", "contents":
                 [_text("建議向主治醫師請教與確認的項目", size="xs", weight="bold", color="#0E6251")]
                 + [_text(t, size="xs", color="#1B2631", margin="sm") for t in items]},
            _text("常見卡關地雷：診斷書漏寫關鍵處置名稱、住院天數與收據明細不符，或未先確認正/副本收據需求。",
                  size="xs", color="#7F8C8D"),
        ]},
        "footer": {"type": "box", "layout": "vertical", "paddingAll": "12px", "contents": [
            _button("查看就醫與出院準備清單",
                    {"type": "message", "label": "查看就醫與出院準備清單", "text": "就醫與出院準備清單"},
                    style="primary", color="#117864"),
        ]},
    })


def build_action_card() -> FlexMessage:
    checks = [
        "✓ 攜帶健保卡、身分證與相關檢查報告",
        "✓ 確認自費醫材明細與醫療費用收據開立份數",
        "✓ 留存醫師診斷證明書正本／副本（依各家規定）",
    ]
    return _flex("【就醫行動清單】顧問協助與出院理賠準備", {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#2E4053", "paddingAll": "16px",
                   "contents": [_text("就醫前行動清單", color="#FFFFFF", weight="bold", size="lg")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "16px",
                 "contents": [_text(t, size="xs", color="#2C3E50") for t in checks]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "12px", "contents": [
            _button("通知專屬顧問協助確認",
                    {"type": "postback", "label": "通知專屬顧問協助確認", "data": "action=notify_agent_care"},
                    style="primary", color="#D35400"),
            _button("出院後我要辦理理賠",
                    {"type": "message", "label": "出院後我要辦理理賠", "text": "申請理賠文件清單"}),
        ]},
    })
