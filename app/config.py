"""集中管理環境變數與共用的 Gemini client。

load_dotenv() 必須在任何模組讀取環境變數之前執行，所以所有模組都從這裡取設定。
Gemini client 採延遲建立，讓單元測試在沒有 API key 時也能匯入模組。
"""
import logging
import os
import time
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# gemini-2.5-flash 已於 2026-10-16 停用；模型名稱一律可由環境變數覆寫
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
GEMINI_ROUTER_MODEL = os.getenv("GEMINI_ROUTER_MODEL") or GEMINI_MODEL
# 主模型忙碌（503/429）時的備援模型
GEMINI_FALLBACK_MODEL = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-3.6-flash")

POLICY_CATALOG_PATH = os.getenv("POLICY_CATALOG_PATH", "data/policies.json")
MEMORY_MAX_TURNS = int(os.getenv("MEMORY_MAX_TURNS", "6"))

GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "").strip()
GOOGLE_SHEET_WORKSHEET = os.getenv("GOOGLE_SHEET_WORKSHEET", "保單明細")
GOOGLE_SHEET_CONTACT_WORKSHEET = os.getenv("GOOGLE_SHEET_CONTACT_WORKSHEET", "諮詢需求")
GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
CRON_TOKEN = os.getenv("CRON_TOKEN", "").strip()

# 顧問白名單（逗號分隔 LINE user id 或共用邀請碼）；未設定時顧問註冊開放（log 警告）
AGENT_WHITELIST = os.getenv("AGENT_WHITELIST", "").strip()
# LINE push 每月免費額度（輕用量方案 200 則）；接近上限先停低優先推播
PUSH_MONTHLY_LIMIT = int(os.getenv("PUSH_MONTHLY_LIMIT", "200"))

# Gemini 為選用：未設定 GEMINI_API_KEY 時，條款問答自動退回關鍵字搜尋，
# 照片辨識與 AI 健診建議停用，其餘功能（選單、建檔紀錄、健診統計）照常。
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip().strip()


def gemini_configured() -> bool:
    return bool(GEMINI_API_KEY)


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"缺少必要環境變數：{name}（請參考 .env.example）")
    return value


def resolve_path(path: str) -> Path:
    """相對路徑一律以專案根目錄為基準，避免因啟動目錄不同而找不到檔案。"""
    p = Path(path)
    return p if p.is_absolute() else BASE_DIR / p


@lru_cache(maxsize=1)
def get_genai_client():
    from google import genai

    return genai.Client(api_key=require_env("GEMINI_API_KEY"))


logger = logging.getLogger(__name__)


def generate_content(contents, config=None, model=None, deidentify=True):
    """呼叫 Gemini，遇到暫時性錯誤（429/503）自動重試，仍失敗改用備援模型。

    deidentify=True（預設）：送出前先遮罩文字中的個資（app/deidentify.py）。
    條款問答（公開條款內容）可傳 False；圖片 Part 不受文字遮罩影響。

    2026-12-15 實測主模型尖峰時段回 503 UNAVAILABLE（high demand），
    單次呼叫直接失敗會讓健診/問答整段掛掉，故集中在此處理。
    """
    if deidentify:
        from app.deidentify import mask_contents

        contents = mask_contents(contents)
    primary = model or GEMINI_MODEL
    models = [primary]
    if GEMINI_FALLBACK_MODEL and GEMINI_FALLBACK_MODEL != primary:
        models.append(GEMINI_FALLBACK_MODEL)
    last_exc = None
    for model_name in models:
        for attempt in range(3):
            try:
                return get_genai_client().models.generate_content(
                    model=model_name, contents=contents, config=config
                )
            except Exception as exc:
                last_exc = exc
                code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
                if code not in (429, 500, 503):
                    raise
                logger.warning(
                    "Gemini 呼叫暫時失敗 model=%s attempt=%s code=%s",
                    model_name, attempt + 1, code,
                )
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
    raise last_exc
