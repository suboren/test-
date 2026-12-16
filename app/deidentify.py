"""去識別化層：文字送往外部 AI（Gemini）或寫入 log 前先遮罩個資。

原則（2026-12-16 使用者規格）：
- 身分證字號、手機/電話、Email、地址、姓名欄位 → [MASKED]
- 保單號碼等長數字串 → 保留末四碼（與建檔遮罩口徑一致）
- 圖片目前仍以記憶體緩衝送 Gemini 辨識、不存檔；本地 OCR 尚未導入
  （見 README 法遵章節），不要把本模組誤解為圖片已去識別化。
"""
import re

MASKED = "[MASKED]"

# 台灣身分證字號：一英文字母 + 1/2 + 8 數字（前後不得接英數）
_ID_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][12]\d{8}(?![0-9])")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# 手機 09xx-xxx-xxx / 市話 0x-xxxx-xxxx（含分隔符）
_PHONE_RE = re.compile(
    r"(?<!\d)(?:09\d{2}[- ]?\d{3}[- ]?\d{3}|0\d{1,2}[- ]\d{3,4}[- ]\d{4})(?!\d)"
)
# 地址：縣市 + 區/鄉/鎮/市 + 路/街/大道 + 段/巷/弄/號（粗略模式，寧可多遮）
_ADDRESS_RE = re.compile(
    r"(?:台北|臺北|新北|桃園|台中|臺中|台南|臺南|高雄|基隆|新竹|嘉義|"
    r"苗栗|彰化|南投|雲林|屏東|宜蘭|花蓮|台東|臺東|澎湖|金門|連江)"
    r"[市縣][^\s，。；、]{0,20}?(?:路|街|大道)[^\s，。；、]{0,12}?號"
    r"(?:之\d+)?(?:\d+樓)?"
)
# 姓名欄位：姓名/要保人/被保險人/申請人/聯絡人 後接名字（2-4 個中文字）
_NAME_FIELD_RE = re.compile(
    r"((?:姓名|要保人|被保險人|申請人|聯絡人|受益人)\s*[:：]?\s*)"
    r"([\u4e00-\u9fff]{2,4})(?=[\s，。；、）)]|$)"
)
# 保單號碼等長數字串：連續 8 碼以上數字（含 - 分隔），保留末四碼。
# 金額通常帶千分位逗號或單位，不會誤傷；年份/日期長度不足不遮。
_LONG_NUMBER_RE = re.compile(r"(?<![\d,])\d[\d-]{6,}\d(?![\d,])")


def _mask_long_number(m: re.Match) -> str:
    digits = re.sub(r"\D", "", m.group(0))
    if len(digits) < 8:
        return m.group(0)
    return "*" * (len(digits) - 4) + digits[-4:]


def mask_text(text):
    """遮罩文字中的個資；非字串原樣回傳。"""
    if not isinstance(text, str) or not text:
        return text
    out = _ID_RE.sub(MASKED, text)
    out = _EMAIL_RE.sub(MASKED, out)
    out = _PHONE_RE.sub(MASKED, out)
    out = _ADDRESS_RE.sub(MASKED, out)
    out = _NAME_FIELD_RE.sub(lambda m: m.group(1) + MASKED, out)
    out = _LONG_NUMBER_RE.sub(_mask_long_number, out)
    return out


def mask_contents(contents):
    """遞迴遮罩 Gemini contents 中的文字部分（str / Part / Content / list）。

    圖片 Part（inline_data / file_data）不動——圖片去識別化需本地 OCR，
    目前未導入，靠上傳引導與不存檔降低風險（見 README）。
    回傳新物件，不修改呼叫端原 contents。
    """
    if isinstance(contents, str):
        return mask_text(contents)
    if isinstance(contents, (list, tuple)):
        return [mask_contents(c) for c in contents]
    # google.genai types.Part：有 text 屬性且非空才是文字部分
    text = getattr(contents, "text", None)
    if isinstance(text, str) and text:
        from google.genai import types

        return types.Part.from_text(text=mask_text(text))
    # google.genai types.Content：parts 列表
    parts = getattr(contents, "parts", None)
    if parts is not None and hasattr(contents, "role"):
        from google.genai import types

        return types.Content(role=contents.role,
                             parts=[mask_contents(p) for p in parts])
    return contents


# 醫療敏感文件關鍵字：一般照片建檔偵測到即中斷（理賠懶人包 session 例外）
SENSITIVE_MEDICAL_KEYWORDS = (
    "診斷證明書", "診斷書", "病歷摘要", "病歷", "出院病歷",
    "手術紀錄", "檢查報告", "檢驗報告", "醫療費用收據",
)


def looks_like_sensitive_medical(text) -> bool:
    if not isinstance(text, str):
        return False
    return any(k in text for k in SENSITIVE_MEDICAL_KEYWORDS)


SENSITIVE_DOC_REPLY = (
    "🛡️ 偵測到醫療敏感文件，為保護您的隱私，系統無法讀取此類文件，"
    "本次未建檔、照片也不會保存。\n\n"
    "若要申請理賠，請輸入「理賠懶人包」：該功能只擷取病名/手術/住院天數"
    "等關鍵字比對保單，不保存照片；或直接打字輸入診斷字眼"
    "（例：膽囊切除手術、住院 3 天、自費 6 萬）。\n"
    "保單建檔請只傳「保障內容一覽表／險種明細頁」，"
    "並先塗掉姓名、身分證字號、地址。"
)

UPLOAD_GUIDE_TEXT = (
    "📸 保單拍照上傳小提醒（去識別化教學）：\n"
    "1. 只拍「保障內容一覽表／險種明細頁」，不要傳身分證、病歷、"
    "診斷證明書或完整保單封面。\n"
    "2. 上傳前請塗掉或遮住：姓名、身分證字號、保單號碼、地址、電話"
    "（系統只需要險種名稱、保額、年期、保費）。\n"
    "3. 光線充足、文字清晰，避免反光遮擋保額數字。\n"
    "4. 照片僅在記憶體中辨識、不保存原圖；保單號碼僅存遮罩後末四碼。\n\n"
    "準備好後直接傳送圖片給我即可！"
)
