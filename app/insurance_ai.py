import io
import logging
import re
from typing import List, Optional

from google.genai import types
from PIL import Image
from pydantic import BaseModel, Field

from app.config import GEMINI_MODEL, generate_content

logger = logging.getLogger(__name__)

DISCLAIMER = "※ 以上資訊僅供參考，實際承保與理賠條件以各保險公司正式保單條款為準。"


class CoverageItem(BaseModel):
    plan_name: str = Field(description="險種完整名稱（主約或附約）")
    plan_type: str = Field(description="主約 或 附約，若無法判斷填 '未標明'")
    sum_insured: str = Field(description="保額或計畫別（例如：100萬元、計畫二、日額2000元）")
    payment_term: str = Field(description="繳費年期或保障期間（例如：20年期、1年期）")
    premium: Optional[str] = Field(default=None, description="該險種保費金額（若有顯示）")


class BenefitItemExtraction(BaseModel):
    label: str = Field(description="給付項目名稱（例：一般身故、意外身故、醫療實支雜費限額、疾病住院日額合計）")
    amount_min: float = Field(description="給付金額下限，單位元（例：723.83萬填 7238300；區間 40.5~360萬填 405000）")
    amount_max: Optional[float] = Field(default=None, description="給付金額上限，單位元；單一金額留空")
    unit: str = Field(default="lump", description="lump=一次給付/限額，daily=日額，monthly=月給付")


class PolicyImageExtraction(BaseModel):
    is_insurance_document: bool = Field(description="這張圖片是否為保單首頁、保障明細或保險相關文件")
    insurer: Optional[str] = Field(default=None, description="保險公司名稱")
    policy_number: Optional[str] = Field(default=None, description="保單號碼（若有顯示）")
    effective_date: Optional[str] = Field(default=None, description="保單生效日")
    payment_frequency: Optional[str] = Field(default=None, description="繳別（年繳、半年繳、季繳、月繳、躉繳）")
    total_premium: Optional[str] = Field(default=None, description="每期總保費金額")
    coverages: List[CoverageItem] = Field(default_factory=list, description="險種與保額明細列表")
    missing_or_blurry_notes: Optional[str] = Field(default=None, description="若圖片模糊、反光或資訊不全的提醒說明")
    is_sensitive_medical_document: bool = Field(default=False, description="是否為診斷證明書、病歷摘要等醫療敏感文件（非保單文件）")
    is_benefit_summary: bool = Field(default=False, description="是否為保障彙總/保障一覽截圖（列出各給付項目與實際給付金額，而非單張保單明細）")
    benefit_items: List[BenefitItemExtraction] = Field(default_factory=list, description="保障彙總的給付項目與金額（元）；非保障彙總留空")


SYSTEM_INSTRUCTION = f"""
你是一位嚴謹、專業的保險條款與商品查詢助理。
請遵守以下規則：
1. 僅根據提供的保單/商品條款文件內容回答，不得自行推測或捏造理賠條件、等待期、除外責任或保費數字。
2. 若文件中未提及或資訊不足，請明確告知「目前提供的文件中未記載此項目，建議向保險公司或合格業務人員確認」。
3. 回答請條列清楚，並盡量指出對應的條款名稱、條次或頁碼。
4. 回覆會顯示在 LINE 聊天室，LINE 不支援 Markdown：請勿使用 **粗體**、# 標題或表格，條列請用「•」或數字。
5. 使用繁體中文回答。
6. 每次回答最後都必須附上這段免責聲明：
   「{DISCLAIMER}」
"""


def ask_insurance_question_with_history(
    question: str,
    policy_file: Optional[types.File] = None,
    history: Optional[List[types.Content]] = None,
    policy_meta: Optional[dict] = None,
) -> str:
    contents: List[types.Content] = list(history or [])

    current_parts: List[types.Part] = []
    if policy_file is not None:
        current_parts.append(
            types.Part.from_uri(file_uri=policy_file.uri, mime_type=policy_file.mime_type)
        )
    prefix = ""
    if policy_meta:
        prefix = f"【查詢商品：{policy_meta['insurer']} - {policy_meta['name']}】\n"
    current_parts.append(types.Part.from_text(text=prefix + question))
    contents.append(types.Content(role="user", parts=current_parts))

    response = generate_content(
        model=GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            temperature=0.1,
        ),
        deidentify=False,  # 條款問答：公開條款內容，不遮罩
    )
    answer = (response.text or "").strip()
    if not answer:
        return "目前無法產生回覆，請稍後再試。\n\n" + DISCLAIMER
    if DISCLAIMER not in answer:
        answer += "\n\n" + DISCLAIMER
    return answer


def _detect_mime_type(image_bytes: bytes) -> str:
    try:
        fmt = (Image.open(io.BytesIO(image_bytes)).format or "").upper()
    except Exception:
        fmt = ""
    return {
        "PNG": "image/png",
        "WEBP": "image/webp",
        "GIF": "image/gif",
        "HEIC": "image/heic",
    }.get(fmt, "image/jpeg")


def parse_policy_image(image_bytes: bytes) -> PolicyImageExtraction:
    # 圖片僅在記憶體緩衝中辨識、不存檔（閱後即焚）；本地 OCR 去識別化
    # 尚未導入，現況與未來路徑見 README 法遵章節。
    prompt = """請仔細檢視這張圖片，判斷是否為保單首頁、投保明細表或保險單據。
若圖片是診斷證明書、病歷摘要等醫療敏感文件，請將 is_sensitive_medical_document 設為 true、is_insurance_document 設為 false，且不要擷取任何欄位內容。
若圖片是「保障彙總／保障一覽」截圖（彙總列出一般身故、意外身故、醫療實支雜費限額、癌症給付、住院日額合計等實際給付項目與金額，而非單張保單的險種明細），請將 is_benefit_summary 設為 true，並把每一項給付填入 benefit_items：label 為項目名稱，amount_min/amount_max 換算為元（例：723.83萬→7238300；40.5~360萬→amount_min 405000、amount_max 3600000；日額 6500~11500/天→unit=daily；每月 1.5~3萬→unit=monthly；其餘 unit=lump）。此時不要擷取保單號碼與險種明細。
若是一般保單明細，請精準擷取保險公司、保單號碼、生效日、繳別、每期總保費，以及表格中每一項「主約/附約險種名稱、保額/計畫別、繳費年期、單項保費」，is_benefit_summary 設為 false、benefit_items 留空。
注意：
- 數字與單位（如萬元、元、計畫別、日額）務必與圖片一致，看不清楚的欄位請留空並在備註說明，切勿猜測。
- 不要擷取姓名、身分證字號、出生日期、地址、電話等個人資料；保障彙總截圖也不要擷取完整保單號碼。"""

    response = generate_content(
        model=GEMINI_MODEL,
        contents=[
            types.Part.from_bytes(data=bytes(image_bytes), mime_type=_detect_mime_type(image_bytes)),
            prompt,
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=PolicyImageExtraction,
            temperature=0.1,
        ),
    )
    if not response.text:
        raise ValueError("Gemini 未回傳影像辨識結果")
    return PolicyImageExtraction.model_validate_json(response.text)


def mask_policy_number(policy_number: Optional[str]) -> str:
    """只保留末 4 碼，避免完整保單號碼留存在試算表與聊天紀錄中。"""
    if not policy_number:
        return ""
    cleaned = re.sub(r"\s+", "", policy_number)
    if len(cleaned) <= 4:
        return cleaned
    return "*" * (len(cleaned) - 4) + cleaned[-4:]


def format_policy_extraction_message(result: PolicyImageExtraction, saved_rows: int = 0) -> str:
    if not result.is_insurance_document:
        return (
            "這張圖片看起來不是保單或保障明細文件喔！\n"
            "請上傳清晰的「保單首頁」或「保障內容明細表」，我就能幫你整理險種與保額。"
        )

    lines = ["📋 保單明細自動整理", ""]
    if result.insurer:
        lines.append(f"🏢 保險公司：{result.insurer}")
    if result.policy_number:
        lines.append(f"🔢 保單號碼：{mask_policy_number(result.policy_number)}")
    if result.effective_date:
        lines.append(f"📅 生效日期：{result.effective_date}")
    if result.payment_frequency or result.total_premium:
        pay_info = " / ".join(
            filter(
                None,
                [
                    result.payment_frequency,
                    f"總保費 {result.total_premium}" if result.total_premium else None,
                ],
            )
        )
        lines.append(f"💳 繳費資訊：{pay_info}")

    lines.append("\n📌 投保險種與保額：")
    if not result.coverages:
        lines.append("（未偵測到明確的險種表格，建議重新拍攝保障明細頁）")
    else:
        for idx, item in enumerate(result.coverages, start=1):
            lines.append(f"{idx}. 【{item.plan_type}】{item.plan_name}")
            detail_parts = [f"保額：{item.sum_insured}", f"年期：{item.payment_term}"]
            if item.premium:
                detail_parts.append(f"保費：{item.premium}")
            lines.append(f"   └ {' ｜ '.join(detail_parts)}")

    if result.missing_or_blurry_notes:
        from app.deidentify import mask_text

        lines.append(f"\n⚠️ 辨識提醒：{mask_text(result.missing_or_blurry_notes)}")

    if saved_rows > 0:
        lines.append(f"\n✅ 已同步寫入 Google Sheets（共 {saved_rows} 筆險種紀錄）")

    lines.append("\n※ 以上為 AI 影像辨識整理，實際保障內容與金額仍以正式保單正本為準。")
    return "\n".join(lines)
