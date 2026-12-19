"""把試算結果改寫成白話；llm 可替換成 Gemini。任何問題都退回固定模板。"""
from __future__ import annotations
import logging
from typing import Callable
from .claims import ClaimResult, template_text, DISCLAIMER_CLAIM
from . import guard

log = logging.getLogger(__name__)

PROMPT = """你是保險資訊整理助理。請把下面的「試算結果」改寫成一般人看得懂的白話說明。
規則：
1. 不可新增、刪除或修改任何數字；只能使用試算結果中出現的數字。
2. 每一點後面保留括號中的條號。
3. 不可使用「一定會賠」「全額」「推薦」「最划算」等字眼，不可建議購買。
4. 最後一行原樣保留免責聲明。
5. 150 字以內。

試算結果：
{result}
"""


def safe_rephrase(r: ClaimResult, llm: Callable[[str], str] | None, audit: list | None = None) -> str:
    base = template_text(r)
    if r.insufficient or llm is None:
        return base
    try:
        out = llm(PROMPT.format(result=base)).strip()
    except Exception as e:                          # LLM 失敗 → 模板
        log.warning("llm failed: %s", e)
        return base
    refs = {l.clause for l in r.lines + r.not_covered}
    # 允許的數字 = 試算結果 ＋ 程式產生的模板中出現的數字（例如每日給付金額）
    allowed = r.allowed_numbers() | set(guard.extract_numbers(base))
    problems = guard.check(out, allowed, refs)
    if DISCLAIMER_CLAIM not in out:
        problems.append("缺少免責聲明")
    if audit is not None:                            # 規格 8.3：保留紀錄
        audit.append({"product_id": r.product_id, "scenario": r.scenario.key,
                      "prompt": base, "output": out, "problems": problems})
    return base if problems else out


def gemini_llm(client, model: str = "gemini-2.5-flash") -> Callable[[str], str]:
    """用 google-genai 的 client 包成 llm(prompt) 函式；模型名稱請依專案設定調整。"""
    def _call(prompt: str) -> str:
        resp = client.models.generate_content(model=model, contents=prompt)
        return resp.text or ""
    return _call
