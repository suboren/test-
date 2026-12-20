"""修正「登入後按建立 Replay 顯示 Load failed」。

兩個原因一起處理：
A. CORS 預檢沒有允許 Authorization 標頭 → 瀏覽器直接擋掉請求。
B. 後端未處理的例外（500）不會經過 CORSMiddleware，回應沒有 CORS 標頭 →
   瀏覽器讀不到錯誤，只顯示 Load failed。

用法（放在建立 app 之後、所有路由之前）：
    from cors_errors import install_cors_and_errors
    install_cors_and_errors(app, origins=["https://suboren.github.io"])
"""
from __future__ import annotations
import logging
import os
import traceback
import uuid
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

log = logging.getLogger("tmf-api")


def _origins_from_env(default: list[str]) -> list[str]:
    raw = os.environ.get("ALLOWED_ORIGINS", "")
    vals = [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]
    return vals or default


def install_cors_and_errors(app: FastAPI, origins: list[str] | None = None) -> list[str]:
    # 明確傳入的 origins（例如 main.allowed_origins()）優先；沒傳才讀 ALLOWED_ORIGINS
    allowed = ([o.strip().rstrip("/") for o in origins if o.strip()] if origins is not None
               else _origins_from_env(["https://suboren.github.io"]))
    if "*" in allowed:
        raise ValueError("ALLOWED_ORIGINS 不可使用 *")

    # A. 明確允許登入標頭與 POST 預檢
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        allow_credentials=False,          # 用 Authorization header，不用 cookie
        max_age=600,
    )

    # B. 所有未處理例外都回 JSON，並自行補上 CORS 標頭（這個回應不會經過 CORSMiddleware）
    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        err_id = uuid.uuid4().hex[:8]
        log.error("unhandled error id=%s %s %s\n%s", err_id, request.method, request.url.path,
                  traceback.format_exc())
        resp = JSONResponse(status_code=500,
                            content={"detail": "伺服器錯誤，請稍後再試", "error_id": err_id})
        origin = request.headers.get("origin", "").rstrip("/")
        if origin in allowed:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
        return resp

    return allowed


def check_required_env(names=("SUPABASE_URL", "SUPABASE_SECRET_KEY", "OWNER_USER_IDS")) -> list[str]:
    """啟動時呼叫：缺少的環境變數會讓登入驗證當掉（情況 B），提早在紀錄裡報出來。"""
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        log.error("缺少環境變數：%s（寫入類 API 會失敗）", ", ".join(missing))
    return missing
