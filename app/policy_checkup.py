import json
import logging

from google.genai import types

from app.config import GEMINI_MODEL, get_genai_client
from app.policy_analytics import UserPolicySummary, format_user_summary_text

logger = logging.getLogger(__name__)

CHECKUP_DISCLAIMER = (
    "※ 以上健診重點與提問方向僅供資料整理與溝通參考，非正式財務或保險規劃建議，"
    "實際保障仍以各保單正本與條款為準。"
)

CHECKUP_SYSTEM_INSTRUCTION = f"""
你是一位條理分明、客觀謹慎的保險健診引導助理。
請根據使用者提供的「保單彙總數據與摘要」，協助整理保費與保障結構的檢視重點與提問方向。

請嚴格遵守以下規則：
1. 僅依據提供的彙總數據與摘要進行分析，不得捏造未出現的保單、保額、理賠條件或保費數字。
2. 若摘要中出現「非固定保額項目」（例如計畫二、日額等未換算成固定保額的項目）或沒有紀錄的類別，
   請明確提醒這是「資料尚不完整或需進一步確認的盲點」，而不是直接斷定「完全沒有保障」。
3. 不得招攬或推薦特定保險公司／商品，也不建議具體加保金額；重點放在結構觀察、檢視盲點與值得向顧問或條款確認的問題。
4. 回覆顯示於 LINE 聊天室，不支援 Markdown：請勿使用 **粗體**、# 標題或表格；段落標題用【】，條列用「•」或數字。
5. 使用繁體中文，語氣專業、好讀，全文約 600 字以內。
6. 結尾必須附上這段免責聲明：
   「{CHECKUP_DISCLAIMER}」
"""


def _serialize_summary_for_prompt(summary: UserPolicySummary) -> str:
    payload = {
        "policy_count": summary.policy_count,
        "matched_rows": summary.matched_rows,
        "estimated_annual_premium_yuan": round(summary.estimated_annual_premium),
        "premium_notes": list(dict.fromkeys(summary.premium_notes)),
        "coverage_by_category": summary.coverage_by_category,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def generate_policy_checkup_guide(summary: UserPolicySummary) -> str:
    if summary.matched_rows == 0:
        return (
            "目前尚無可用的保單明細紀錄，無法進行結構檢視。\n"
            "建議先上傳保單首頁或保障明細照片完成建檔，再回來查看健診重點。"
        )

    prompt = f"""請根據以下保單彙總資料，產出保費與保障結構健診重點及建議下一步提問方向。

【文字摘要】
{format_user_summary_text(summary)}

【結構化統計明細】
{_serialize_summary_for_prompt(summary)}

請依下列三個段落組織回覆：
【保費與保障結構觀察】簡述推估總年繳保費與各類別保額分布，指出哪些類別有數值保額、哪些只有非固定保額項目或尚無紀錄。
【保單健診檢視重點】列出 3～4 個值得留意的結構或資料盲點（例如：計畫別需對照條款看實支上限、跨類別保障平衡、繳別換算提醒等）。
【建議提問與確認方向】提供 3～4 個具體問題或補充資訊方向（例如：詢問特定保單的等待期／除外責任、補充家庭責任或預算考量）。"""

    response = get_genai_client().models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=CHECKUP_SYSTEM_INSTRUCTION,
            temperature=0.2,
        ),
    )
    text = (response.text or "").strip()
    if not text:
        return "目前無法產生保單健診重點，請稍後再試。"
    if CHECKUP_DISCLAIMER not in text:
        text += "\n\n" + CHECKUP_DISCLAIMER
    return text
