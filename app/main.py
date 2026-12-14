"""FastAPI 入口：健康檢查與 LINE Webhook。"""

from __future__ import annotations

import json
import logging

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse

from .config import Settings
from .handlers import BotHandler
from .line_client import verify_signature
from .sheets import build_sheets_appender

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    handler: BotHandler | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    handler = handler or BotHandler(
        settings, sheets=build_sheets_appender(settings)
    )

    app = FastAPI(title="insurance-line-bot")

    @app.get("/")
    def root() -> dict[str, str]:
        return {"service": "insurance-line-bot", "status": "ok"}

    @app.get("/health")
    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/webhook")
    async def webhook(
        request: Request,
        x_line_signature: str = Header(default=""),
    ) -> JSONResponse:
        body = await request.body()
        if not settings.line_channel_secret:
            logger.warning("LINE_CHANNEL_SECRET 未設定，拒絕 webhook")
            return JSONResponse(
                status_code=503,
                content={"detail": "LINE_CHANNEL_SECRET not configured"},
            )
        if not verify_signature(
            body, x_line_signature, settings.line_channel_secret
        ):
            return JSONResponse(
                status_code=400, content={"detail": "invalid signature"}
            )
        try:
            payload = json.loads(body.decode("utf-8")) if body else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse(
                status_code=400, content={"detail": "invalid json"}
            )
        handler.handle_events(payload.get("events", []))
        return JSONResponse(content={"status": "ok"})

    return app


app = create_app()
