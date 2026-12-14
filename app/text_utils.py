import re

LINE_TEXT_LIMIT = 4900  # LINE 文字訊息上限 5000 字，保留緩衝


def to_line_text(text: str, limit: int = LINE_TEXT_LIMIT) -> str:
    """LINE 不渲染 Markdown：移除粗體／標題記號、把清單符號換成「•」，並截斷過長內容。"""
    if not text:
        return ""
    # 粗體內容不得含 * 或 _，避免誤刪遮罩字串（例如保單號碼 ******5678）
    text = re.sub(r"\*\*([^*\n]+?)\*\*", r"\1", text)
    text = re.sub(r"__([^_\n]+?)__", r"\1", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^(\s*)[\*\-]\s+", r"\1• ", text, flags=re.MULTILINE)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > limit:
        text = text[: limit - 20].rstrip() + "\n…（內容過長已截斷）"
    return text
