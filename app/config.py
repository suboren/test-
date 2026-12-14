"""環境設定：所有密鑰只從環境變數讀取，絕不寫入程式碼或 log。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    """應用程式設定。"""

    line_channel_secret: str = ""
    line_channel_access_token: str = ""
    google_sheet_id: str = ""
    google_application_credentials: str = ""
    pdf_dir: Path = Path("data/pdfs")
    port: int = 8080

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            line_channel_secret=os.environ.get("LINE_CHANNEL_SECRET", ""),
            line_channel_access_token=os.environ.get(
                "LINE_CHANNEL_ACCESS_TOKEN", ""
            ),
            google_sheet_id=os.environ.get("GOOGLE_SHEET_ID", ""),
            google_application_credentials=os.environ.get(
                "GOOGLE_APPLICATION_CREDENTIALS", ""
            ),
            pdf_dir=Path(os.environ.get("PDF_DIR", "data/pdfs")),
            port=int(os.environ.get("PORT", "8080")),
        )

    @property
    def sheets_configured(self) -> bool:
        return bool(self.google_sheet_id)


def mask_user_id(user_id: str) -> str:
    """遮罩 LINE user ID，只保留前後各 2 碼供除錯辨識。"""
    if len(user_id) <= 4:
        return "****"
    return f"{user_id[:2]}***{user_id[-2:]}"
