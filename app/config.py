"""集中管理環境變數與共用的 Gemini client。

load_dotenv() 必須在任何模組讀取環境變數之前執行，所以所有模組都從這裡取設定。
Gemini client 採延遲建立，讓單元測試在沒有 API key 時也能匯入模組。
"""
import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

# gemini-2.5-flash 已於 2026-10-16 停用；模型名稱一律可由環境變數覆寫
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
GEMINI_ROUTER_MODEL = os.getenv("GEMINI_ROUTER_MODEL") or GEMINI_MODEL

POLICY_CATALOG_PATH = os.getenv("POLICY_CATALOG_PATH", "data/policies.json")
MEMORY_MAX_TURNS = int(os.getenv("MEMORY_MAX_TURNS", "6"))

GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "").strip()
GOOGLE_SHEET_WORKSHEET = os.getenv("GOOGLE_SHEET_WORKSHEET", "保單明細")
GOOGLE_SHEET_CONTACT_WORKSHEET = os.getenv("GOOGLE_SHEET_CONTACT_WORKSHEET", "諮詢需求")
GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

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
