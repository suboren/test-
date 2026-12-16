"""白話文理賠申請懶人包：診斷字眼 → 可申請保單/文件/關鍵字清單。

使用者打字輸入診斷證明書字眼（或拍照辨識診斷書關鍵字），
以規則比對保戶建檔保單（沿用 preclaim_calc 依實際額度試算），
列出可向哪幾家/哪幾張申請、每家需備文件、診斷書必須出現的
關鍵字、申請步驟與 2 年請求權時效提醒。不保證理賠結果。
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from linebot.v3.messaging import FlexContainer, FlexMessage

from app import config, plain_reply, preclaim_calc
from app.preclaim import DISCLAIMER as PRECLAIM_DISCLAIMER

logger = logging.getLogger("insurance-line-bot")

TRIGGERS = ("理賠懶人包", "理賠申請懶人包", "申請理賠懶人包", "理賠文件懶人包")
INTRO = (
    "📦 理賠懶人包：把診斷書字眼打給我，或傳診斷書照片。\n"
    "例：膽囊切除手術、住院 3 天、自費 6 萬。\n"
    "我會告訴你向哪幾家申請、準備什麼文件。\n"
    "⚠️ 照片不保存，請先遮住身分證字號。"
)
DISCLAIMER = PRECLAIM_DISCLAIMER

BASE_DOCUMENTS = [
    "理賠申請書（各保險公司格式，可向公司/顧問索取或官網下載）",
    "診斷證明書正本",
    "醫療費用收據與費用明細表",
    "身分證影本（被保險人；受益人不同時另附受益人身分證）",
    "存摺影本（理賠金匯款帳戶）",
]
KIND_DOCUMENTS = {
    "real_expense": [
        "實支實付：收據正本優先；多家申請注意各公司正本/副本受理規定，"
        "同一費用不得重複申請超過實際支出",
    ],
    "daily": ["住院日額：診斷書須載明住院起訖日期與天數"],
    "surgery": ["手術定額：手術紀錄/麻醉紀錄（如保險公司要求補件）"],
    "cancer": ["癌症定額：病理組織檢查報告（確診依據）"],
    "accident": [
        "意外險：事故證明文件（報案紀錄/事故證明，如有）；骨折附 X 光或影像報告",
    ],
    "medical_fixed": [],
}

ACCIDENT_WORDS = ("意外", "骨折", "車禍", "跌倒", "受傷", "扭傷", "挫傷")
CANCER_WORDS = ("癌", "腫瘤", "重大傷病", "化療", "標靶", "免疫治療")
SURGERY_RE = re.compile(r"([一-鿿]{2,12}?(?:切除|手術|鏡|置換|修補|縫合|引流|摘除))")
ICD_RE = re.compile(r"\b([A-Z]\d{2}(?:\.\d{1,2})?)\b")


def is_trigger(text: str) -> bool:
    return (text or "").strip() in TRIGGERS


@dataclass
class DiagnosisInfo:
    raw: str
    surgery_terms: List[str] = field(default_factory=list)
    icd_codes: List[str] = field(default_factory=list)
    hospital_days: Optional[int] = None
    self_pay: Optional[float] = None
    is_accident: bool = False
    is_cancer: bool = False
    scenario: str = "住院＋手術"


def parse_diagnosis(text: str) -> DiagnosisInfo:
    t = (text or "").strip()
    info = DiagnosisInfo(raw=t)
    info.surgery_terms = list(dict.fromkeys(SURGERY_RE.findall(t)))[:5]
    info.icd_codes = list(dict.fromkeys(ICD_RE.findall(t)))[:3]
    info.hospital_days = preclaim_calc.extract_hospital_days(t)
    info.self_pay = preclaim_calc.extract_self_pay(t)
    info.is_accident = any(w in t for w in ACCIDENT_WORDS)
    info.is_cancer = any(w in t for w in CANCER_WORDS)
    if info.is_cancer or info.is_accident:
        info.scenario = "其他疾病/意外"
    elif "門診" in t and not info.hospital_days:
        info.scenario = "門診手術/處置"
    elif any(w in t for w in ("自費醫材", "標靶", "免疫", "新式療法")):
        info.scenario = "自費醫材/新式療法"
    return info


def certificate_keywords(info: DiagnosisInfo) -> List[str]:
    """診斷書必須出現的關鍵字清單（依情境）。"""
    keywords = ["診斷病名（完整病名，勿只寫症狀）"]
    if info.surgery_terms:
        keywords.append(
            f"手術完整名稱（例：{'、'.join(info.surgery_terms)}，須與手術表名稱對得上）")
    elif "手術" in info.raw:
        keywords.append("手術完整名稱（須與各保單手術表名稱對得上）")
    if info.hospital_days or "住院" in info.raw:
        keywords.append("住院起訖日期與住院天數（日額/實支計算依據）")
    if info.icd_codes:
        keywords.append(f"國際疾病分類碼 ICD（你輸入的 {'、'.join(info.icd_codes)}，請核對無誤）")
    else:
        keywords.append("國際疾病分類碼 ICD（如診斷書有載明，請確認與病名一致）")
    if info.is_accident:
        keywords.append("意外事故發生日期、經過與受傷部位（證明非疾病所致）")
    if info.is_cancer:
        keywords.append("癌症確診日期與病理報告結論（等待期與給付認定依據）")
    keywords.append("醫師囑言/休養天數（如申請日額、失能或看護給付）")
    keywords.append("切勿要求醫師開立不實內容；寫法有疑問先問顧問再請醫師補充說明")
    return keywords


@dataclass
class ClaimPack:
    info: DiagnosisInfo
    calc: preclaim_calc.PreclaimCalc
    insurers: List[str] = field(default_factory=list)
    documents: List[str] = field(default_factory=list)
    keywords: List[str] = field(default_factory=list)


def build_pack(rows: List[Dict[str, Any]], diagnosis_text: str) -> ClaimPack:
    info = parse_diagnosis(diagnosis_text)
    calc = preclaim_calc.calculate(rows, info.scenario, diagnosis_text)
    insurers = list(dict.fromkeys(item.insurer for item in calc.items))
    documents = list(BASE_DOCUMENTS)
    kinds = {item.kind for item in calc.items}
    for kind in ("real_expense", "daily", "surgery", "cancer", "accident"):
        if kind in kinds or (kind == "accident" and info.is_accident) \
                or (kind == "cancer" and info.is_cancer):
            documents += KIND_DOCUMENTS.get(kind, [])
    return ClaimPack(info=info, calc=calc, insurers=insurers,
                     documents=list(dict.fromkeys(documents)),
                     keywords=certificate_keywords(info))


def format_pack_text(pack: ClaimPack) -> str:
    info, calc = pack.info, pack.calc
    lines = [f"📦 理賠申請懶人包（診斷字眼：{info.raw[:60]}）", ""]
    if calc.items:
        lines.append(f"🏢 可以申請的保險公司：{'、'.join(pack.insurers)}")
        lines.append("📋 對應保單與額度（依你的建檔資料）：")
        lines += [f"• {item.label()}" for item in calc.items]
        lines += ["", "🧾 金額試算："] + [f"• {line}" for line in calc.lines]
        lines.append(f"✅ 估可申請合計：{calc.estimate_text}")
        if calc.missing:
            lines.append(f"⚠️ 還缺：{'、'.join(dict.fromkeys(calc.missing))}")
    else:
        lines.append("🏢 目前查不到與此診斷相關的建檔保單額度。")
        lines.append("請先傳保單照片建檔或輸入「同步保單」，我就能逐張比對；"
                     "下方文件與關鍵字清單仍可先準備。")
    lines += ["", "🗂️ 每家需備文件："] + [f"• {d}" for d in pack.documents]
    lines += ["", "🔑 診斷書必須出現的關鍵字："] + [f"• {k}" for k in pack.keywords]
    lines += [
        "",
        "📝 申請步驟：",
        "1. 出院時向醫院申請診斷證明書與收據/明細（份數依申請家數，實支注意正副本）。",
        "2. 逐家填寫理賠申請書，附上上方文件，郵寄或臨櫃/線上送件。",
        "3. 保留送件證明與文件影本，追蹤各公司補件通知。",
        "4. 理賠金入帳後核對金額與試算差異，有疑問請顧問協助申覆。",
        "",
        "⏰ 時限提醒：保險金請求權時效為 2 年（保險法第 65 條，"
        "自知悉得請求之日起算），不要拖到過期；文件齊全越早送件越好。",
        "",
        "📌 注意事項：",
    ] + [f"• {n}" for n in preclaim_calc.NOTES] + ["", DISCLAIMER]
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def short_pack_text(pack: ClaimPack) -> str:
    """第一層短結論：向哪幾家申請、大概多少、先準備什麼。"""
    calc = pack.calc
    lines = ["📦 先看結論"]
    if calc.items:
        lines.append(f"🏢 向這幾家申請：{'、'.join(pack.insurers)}")
        lines.append(f"✅ 大概可申請：{calc.estimate_text}")
    else:
        lines.append("🔴 查不到相關保單，先建檔或同步保單。")
    lines.append("🗂️ 先準備：診斷書、收據明細、身分證、存摺影本。")
    lines.append("⏰ 申請期限 2 年，不要拖。")
    lines.append("👇 點「看詳細說明」看完整文件和關鍵字。")
    return plain_reply.short_text("\n".join(lines))


def detail_pack_text(pack: ClaimPack) -> str:
    return format_pack_text(pack)


# ---------------------------------------------------------------- session
class ClaimPackSessionStore:
    """等待診斷字眼/照片的 session（記憶體、TTL 30 分鐘）。"""

    def __init__(self, ttl_seconds: int = 30 * 60):
        self.ttl = ttl_seconds
        self._sessions: Dict[str, dict] = {}
        self._lock = threading.Lock()

    def start(self, user_key: str) -> dict:
        with self._lock:
            self._sessions[user_key] = {"state": "awaiting_diagnosis",
                                        "expires": time.time() + self.ttl}
            return self._sessions[user_key]

    def get(self, user_key: str) -> Optional[dict]:
        with self._lock:
            s = self._sessions.get(user_key)
            if not s or s["expires"] <= time.time():
                self._sessions.pop(user_key, None)
                return None
            return s

    def clear(self, user_key: str) -> None:
        with self._lock:
            self._sessions.pop(user_key, None)


sessions = ClaimPackSessionStore()


# ---------------------------------------------------------------- 診斷書拍照辨識
def parse_certificate_image(image_bytes: bytes) -> str:
    """Gemini 辨識診斷書關鍵字 → 組成診斷字眼文字（不擷取個資、結果再遮罩）。

    圖片僅在記憶體緩衝辨識、不存檔；本地 OCR 未導入（見 README 法遵章節）。
    """
    from google.genai import types
    from pydantic import BaseModel, Field

    from app.insurance_ai import _detect_mime_type

    class CertificateExtraction(BaseModel):
        is_certificate: bool = Field(description="是否為診斷證明書/醫療文件")
        diagnosis: Optional[str] = Field(default=None, description="診斷病名")
        surgery: Optional[str] = Field(default=None, description="手術名稱")
        hospital_days: Optional[int] = Field(default=None, description="住院天數")
        icd_code: Optional[str] = Field(default=None, description="ICD 疾病分類碼")
        accident_desc: Optional[str] = Field(default=None, description="意外事故描述")
        self_pay: Optional[str] = Field(default=None, description="自費金額")

    prompt = (
        "請檢視這張圖片是否為診斷證明書或醫療文件，只擷取理賠比對需要的關鍵字："
        "診斷病名、手術名稱、住院天數、ICD 碼、意外事故描述、自費金額。"
        "不要擷取姓名、身分證字號、生日、地址、電話等個人資料；看不清楚留空，勿猜測。"
    )
    response = config.generate_content(
        model=config.GEMINI_MODEL,
        contents=[
            types.Part.from_bytes(data=bytes(image_bytes),
                                  mime_type=_detect_mime_type(image_bytes)),
            prompt,
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=CertificateExtraction,
            temperature=0.1,
        ),
    )
    if not response.text:
        raise ValueError("Gemini 未回傳診斷書辨識結果")
    ext = CertificateExtraction.model_validate_json(response.text)
    if not ext.is_certificate:
        return ""
    parts = [p for p in (ext.diagnosis, ext.surgery, ext.accident_desc) if p]
    if ext.hospital_days:
        parts.append(f"住院 {ext.hospital_days} 天")
    if ext.icd_code:
        parts.append(ext.icd_code)
    if ext.self_pay:
        parts.append(f"自費 {ext.self_pay}")
    from app.deidentify import mask_text

    return mask_text("、".join(parts))


# ---------------------------------------------------------------- Flex 卡片
def build_pack_card(pack: ClaimPack) -> FlexMessage:
    calc = pack.calc
    body = [{"type": "text", "wrap": True, "size": "sm",
             "text": f"診斷字眼：{pack.info.raw[:60]}"}]
    if calc.items:
        body.append({"type": "text", "wrap": True, "size": "sm", "weight": "bold",
                     "margin": "md",
                     "text": f"🏢 可申請：{'、'.join(pack.insurers)}"})
        body.append({"type": "text", "wrap": True, "size": "sm",
                     "text": f"✅ 估可申請合計：{calc.estimate_text}"})
    else:
        body.append({"type": "text", "wrap": True, "size": "sm", "margin": "md",
                     "text": "查不到相關建檔保單，請先建檔/同步保單再比對。"})
    body.append({"type": "text", "wrap": True, "size": "sm", "color": "#553C9A",
                 "margin": "md",
                 "text": "⏰ 申請期限 2 年，不要拖。點下方看文件清單。"})
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#553C9A",
                   "paddingAll": "16px", "contents": [
                       {"type": "text", "text": "📦 理賠申請懶人包",
                        "color": "#FFFFFF", "weight": "bold", "size": "lg"}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents":
                       plain_reply.detail_buttons("claim_assist", has_reason=False) + [
                       {"type": "button", "style": "primary", "color": "#2F855A",
                        "height": "sm",
                        "action": {"type": "postback", "label": "🏥 理賠預審試算",
                                   "data": "action=start_preclaim",
                                   "displayText": "理賠預審"}},
                       {"type": "button", "style": "secondary", "height": "sm",
                        "action": {"type": "postback", "label": "👨‍💼 找顧問協助申請",
                                   "data": "action=contact_advisor",
                                   "displayText": "找顧問"}},
                   ]},
    }
    return FlexMessage(alt_text="理賠申請懶人包",
                       contents=FlexContainer.from_dict(bubble))
