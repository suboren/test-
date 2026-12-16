import json
import logging

from google.genai import types

from app.checkup_benchmarks import BENCHMARK_TEXT
from app.checkup_evidence import evidence_prompt_text
from app import plain_reply
from app.config import GEMINI_MODEL, generate_content
from app.policy_analytics import UserPolicySummary, format_user_summary_text

logger = logging.getLogger(__name__)

CHECKUP_DISCLAIMER = "※ 這是依建檔數字粗估，僅供參考；實際以保單條款為準。"

CHECKUP_SYSTEM_INSTRUCTION = f"""
你是直接講重點的保險健診助理。使用者不要模稜兩可的建議，要你講出客戶真正的問題。

嚴格遵守：
1. 禁止空泛句式：「需確認」「建議檢視」「可能」「視情況」「值得留意」不得作為結論。
   每個結論必須是明確判斷（不足／僅達下限／相對充足／分散／偏低）。
2. 每個結論必須引用使用者實際數字（保額、保費、張數、佔比），並對照基準：
   {BENCHMARK_TEXT}
   指出缺口額度時必須附數據佐證並標來源，缺口金額寫算式
   （基準下限 - 現有保額 = 還差多少）：
   {evidence_prompt_text()}
3. 依嚴重度列出前 3 個真正的問題，每點格式固定：
   問題 → 數字證據 → 影響 → 具體下一步（補什麼類型、約多少額度，或先查什麼）。
   可以建議保障類型與約略額度，不得推薦特定保險公司或商品名稱。
4. 資料不足以判斷時，直接說缺什麼資料、為什麼影響判斷、使用者傳什麼給 Bot 就能補
   （例如實支計畫別未換算成固定保額，傳保障明細照片即可補），不要用模糊話帶過，
   也不要把「沒有紀錄」寫成「可能有保障」。
5. 不得捏造未出現的保單、保額、保費或理賠條件；沒有收入資料時，
   用具體情境算術判斷（如「以年收入 60 萬計僅 X 倍」），不要只說無法判斷。
6. 回覆顯示於 LINE，先給白話短結論：全文 5 行以內、300 字以內，
   每點一行、圖示開頭；不要用術語（風險轉嫁、配置、門檻、基準下限），
   改說「出事時不用自己全付、這樣分錢、大概需要多少、至少要有」。
   完整數字依據使用者點「看為什麼」才展開，這裡不要整段貼上。
7. 若結構化明細含 benefit_summary（保障彙總/實際給付），缺口判斷一律以它為準，
   coverage_by_category 的保額加總僅供對照、不得用來判不足；無 benefit_summary 時
   必須明說目前是保額加總口徑、可能與實際給付不同，請使用者上傳保障彙總圖修正。
8. 免責聲明只放在最後一行，不要在結論中稀釋判斷：
   「{CHECKUP_DISCLAIMER}」
"""


def _serialize_summary_for_prompt(summary: UserPolicySummary) -> str:
    payload = {
        "policy_count": summary.policy_count,
        "matched_rows": summary.matched_rows,
        "estimated_annual_premium_yuan": round(summary.estimated_annual_premium),
        "premium_notes": list(dict.fromkeys(summary.premium_notes)),
        "coverage_by_category": summary.coverage_by_category,
        "coverage_basis": summary.coverage_basis,
        "benefit_summary": (summary.benefit_summary.to_dict()
                            if summary.benefit_summary else None),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def generate_policy_checkup_guide(summary: UserPolicySummary) -> str:
    if summary.matched_rows == 0 and not summary.benefit_summary:
        return (
            "目前沒有保單明細紀錄，無法判斷保障缺口——這是資料缺口，不是保障充足。\n"
            "請上傳保單首頁或保障明細照片建檔，我就能依實際數字給結論。"
        )

    prompt = f"""依以下保單數據，直接指出這位客戶真正的問題，不要模稜兩可。

【文字摘要】
{format_user_summary_text(summary)}

【結構化統計明細】
{_serialize_summary_for_prompt(summary)}

輸出格式（白話短結論，5 行以內）：
🛡️ 先看結論
🔴 真正的問題第 1 個 + 還差多少 + 下一步
🟡 真正的問題第 2 個 + 還差多少 + 下一步
👇 點「看為什麼」看數字依據，點「看詳細說明」看完整算法。
最後一行放免責聲明。"""

    response = generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=CHECKUP_SYSTEM_INSTRUCTION,
            temperature=0.2,
        ),
    )
    text = (response.text or "").strip()
    if not text:
        return "目前無法產生保單健診判斷，請稍後再試。"
    text = plain_reply.short_text(text, max_lines=6)
    if CHECKUP_DISCLAIMER not in text:
        text += "\n" + CHECKUP_DISCLAIMER
    return plain_reply.dedupe_lines(text)
