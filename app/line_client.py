"""LINE Messaging API 用戶端（僅用標準函式庫 urllib）與簽章驗證。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import urllib.request
from typing import Any, Callable

logger = logging.getLogger(__name__)

LINE_API_BASE = "https://api.line.me/v2/bot"

# opener 可注入以便測試；預設使用 urllib.request.urlopen
Opener = Callable[..., Any]


def verify_signature(body: bytes, signature: str, channel_secret: str) -> bool:
    """驗證 LINE Webhook 的 X-Line-Signature（HMAC-SHA256，固定時間比較）。"""
    if not signature or not channel_secret:
        return False
    digest = hmac.new(
        channel_secret.encode("utf-8"), body, hashlib.sha256
    ).digest()
    expected = base64.b64encode(digest).decode("utf-8")
    return hmac.compare_digest(expected, signature)


def text_message(text: str) -> dict[str, str]:
    return {"type": "text", "text": text}


class LineClient:
    """最小 LINE API 用戶端：回覆訊息、取得圖片訊息中繼資料。"""

    def __init__(
        self,
        access_token: str,
        opener: Opener | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._access_token = access_token
        self._opener: Opener = opener or urllib.request.urlopen
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self._access_token)

    def _headers(self, content_type: str | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self._access_token}"}
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def reply(self, reply_token: str, messages: list[dict[str, Any]]) -> None:
        """透過 reply API 回覆；失敗只記錄狀態，不記錄 token 或完整內容。"""
        if not self.configured:
            logger.warning("LINE access token 未設定，略過回覆")
            return
        payload = json.dumps(
            {"replyToken": reply_token, "messages": messages[:5]}
        ).encode("utf-8")
        request = urllib.request.Request(
            f"{LINE_API_BASE}/message/reply",
            data=payload,
            headers=self._headers("application/json"),
            method="POST",
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                logger.info("LINE reply 完成，status=%s", response.status)
        except Exception as exc:  # noqa: BLE001 - 回覆失敗不應讓 webhook 500
            logger.warning("LINE reply 失敗：%s", type(exc).__name__)

    def fetch_content_metadata(self, message_id: str) -> dict[str, Any]:
        """取得圖片訊息的 Content-Type 與大小，不保存照片位元組（隱私預設）。"""
        if not self.configured:
            return {}
        request = urllib.request.Request(
            f"{LINE_API_BASE}/message/{message_id}/content",
            headers=self._headers(),
            method="GET",
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                headers = response.headers
                length = headers.get("Content-Length", "")
                return {
                    "content_type": headers.get("Content-Type", ""),
                    "size_bytes": int(length) if length.isdigit() else None,
                }
        except Exception as exc:  # noqa: BLE001
            logger.warning("取得 LINE 訊息內容失敗：%s", type(exc).__name__)
            return {}
