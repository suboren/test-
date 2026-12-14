"""Google Sheets 選用整合：照片建檔與保單健診紀錄。

未設定 GOOGLE_SHEET_ID 時完全不啟用；google-auth 採 lazy import，
App 在沒有試算表設定時仍可正常運作。
"""

from __future__ import annotations

import json
import logging
import urllib.request
from typing import Any, Callable

from .config import Settings

logger = logging.getLogger(__name__)

_SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
Transport = Callable[..., Any]


class SheetsAppender:
    """以服務帳戶憑證將一列資料 append 到試算表。"""

    def __init__(
        self,
        sheet_id: str,
        credentials_path: str = "",
        transport: Transport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._sheet_id = sheet_id
        self._credentials_path = credentials_path
        self._transport: Transport = transport or urllib.request.urlopen
        self._timeout = timeout
        self._credentials: Any = None

    def _access_token(self) -> str:
        if self._credentials is None:
            from google.auth import default as google_default
            from google.oauth2 import service_account

            if self._credentials_path:
                self._credentials = (
                    service_account.Credentials.from_service_account_file(
                        self._credentials_path, scopes=[_SHEETS_SCOPE]
                    )
                )
            else:
                # Cloud Run 上使用 runtime service account（ADC）
                self._credentials, _ = google_default(scopes=[_SHEETS_SCOPE])
        if not self._credentials.valid:
            from google.auth.transport.requests import Request

            self._credentials.refresh(Request())
        return str(self._credentials.token)

    def append_row(self, values: list[Any]) -> bool:
        """Append 一列；失敗回傳 False，不拋例外影響 webhook 回覆。"""
        try:
            url = (
                "https://sheets.googleapis.com/v4/spreadsheets/"
                f"{self._sheet_id}/values/A1:append"
                "?valueInputOption=USER_ENTERED"
            )
            payload = json.dumps({"values": [values]}).encode("utf-8")
            request = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "Authorization": f"Bearer {self._access_token()}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with self._transport(request, timeout=self._timeout) as response:
                return 200 <= response.status < 300
        except Exception as exc:  # noqa: BLE001
            logger.warning("寫入 Google Sheets 失敗：%s", type(exc).__name__)
            return False


def build_sheets_appender(settings: Settings) -> SheetsAppender | None:
    if not settings.sheets_configured:
        return None
    return SheetsAppender(
        sheet_id=settings.google_sheet_id,
        credentials_path=settings.google_application_credentials,
    )
