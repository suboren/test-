import logging
import os
import threading
from datetime import datetime
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import google.auth
import gspread
from google.oauth2.service_account import Credentials

from app.config import (
    GOOGLE_SERVICE_ACCOUNT_FILE,
    GOOGLE_SHEET_CONTACT_WORKSHEET,
    GOOGLE_SHEET_ID,
    GOOGLE_SHEET_WORKSHEET,
    resolve_path,
)
from app.insurance_ai import PolicyImageExtraction, mask_policy_number

logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]
TZ = ZoneInfo("Asia/Taipei")

HEADERS = [
    "建檔時間",
    "LINE User ID",
    "保險公司",
    "保單號碼",
    "生效日期",
    "繳別",
    "總保費",
    "險種名稱",
    "主/附約",
    "保額/計畫別",
    "繳費年期",
    "單項保費",
    "辨識備註",
    # 尾端新增（不動既有欄位順序）：辨識這筆資料是哪位好友的；
    # 唯一鍵仍是第 2 欄 LINE User ID，顯示名稱僅供人工辨識。
    "LINE 顯示名稱",
]
CONTACT_HEADERS = ["登記時間", "LINE User ID", "諮詢需求內容", "LINE 顯示名稱"]


def _now_str() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


class PolicySheetsExporter:
    """以 Service Account 讀寫 Google Sheets。

    寫入一律使用 RAW，避免 OCR 結果中以「=」開頭的字串被當成公式執行。
    """

    def __init__(
        self,
        spreadsheet_id: Optional[str] = None,
        worksheet_name: Optional[str] = None,
        credentials_path: Optional[str] = None,
        contact_worksheet_name: Optional[str] = None,
    ):
        self.spreadsheet_id = spreadsheet_id or GOOGLE_SHEET_ID
        if not self.spreadsheet_id:
            raise RuntimeError("未設定 GOOGLE_SHEET_ID")
        self.worksheet_name = worksheet_name or GOOGLE_SHEET_WORKSHEET
        self.contact_worksheet_name = contact_worksheet_name or GOOGLE_SHEET_CONTACT_WORKSHEET
        self.credentials_path = str(resolve_path(credentials_path or GOOGLE_SERVICE_ACCOUNT_FILE))
        self._spreadsheet = None
        self._worksheets: Dict[str, gspread.Worksheet] = {}
        self._lock = threading.Lock()

    def _get_spreadsheet(self):
        if self._spreadsheet is None:
            if os.path.exists(self.credentials_path):
                creds = Credentials.from_service_account_file(self.credentials_path, scopes=SCOPES)
            else:
                # Cloud Run 等環境：直接使用服務本身的身分（把試算表共用給該服務帳戶即可）
                creds, _ = google.auth.default(scopes=SCOPES)
            self._spreadsheet = gspread.authorize(creds).open_by_key(self.spreadsheet_id)
        return self._spreadsheet

    def _get_worksheet(self, title: str, headers: List[str]) -> gspread.Worksheet:
        with self._lock:
            if title in self._worksheets:
                return self._worksheets[title]
            spreadsheet = self._get_spreadsheet()
            try:
                ws = spreadsheet.worksheet(title)
            except gspread.WorksheetNotFound:
                ws = spreadsheet.add_worksheet(title=title, rows=1000, cols=max(20, len(headers)))
            first_row = ws.row_values(1)
            if not first_row:
                ws.append_row(headers, value_input_option="RAW")
            elif first_row == headers[: len(first_row)] \
                    and len(first_row) < len(headers):
                # 舊表缺尾端新欄位（如 LINE 顯示名稱）：只補標題，不動既有資料
                try:
                    for idx in range(len(first_row), len(headers)):
                        ws.update_cell(1, idx + 1, headers[idx])
                    logger.info("工作表「%s」已補上新欄位標題 %s",
                                title, headers[len(first_row):])
                except Exception:
                    logger.exception("補工作表「%s」新欄位標題失敗", title)
            elif first_row[: len(headers)] != headers:
                logger.warning("工作表「%s」的標題列與預期不同，請確認欄位順序", title)
            self._worksheets[title] = ws
            return ws

    def append_policy_extraction(self, extraction: PolicyImageExtraction, user_id: str = "",
                                 display_name: str = "") -> int:
        if not extraction.is_insurance_document:
            return 0

        ws = self._get_worksheet(self.worksheet_name, HEADERS)
        common_prefix = [
            _now_str(),
            user_id,
            extraction.insurer or "",
            mask_policy_number(extraction.policy_number),
            extraction.effective_date or "",
            extraction.payment_frequency or "",
            extraction.total_premium or "",
        ]
        note = extraction.missing_or_blurry_notes or ""

        rows: List[List[str]] = []
        for item in extraction.coverages:
            rows.append(
                common_prefix
                + [
                    item.plan_name,
                    item.plan_type,
                    item.sum_insured,
                    item.payment_term,
                    item.premium or "",
                    note,
                    display_name or "",
                ]
            )
        if not rows:
            rows.append(common_prefix + ["", "", "", "", "", note or "未偵測到險種明細表格",
                                         display_name or ""])

        ws.append_rows(rows, value_input_option="RAW")
        return len(rows)

    def fetch_all_records(self) -> List[Dict[str, str]]:
        ws = self._get_worksheet(self.worksheet_name, HEADERS)
        # 保持字串，避免保單號碼、日期被轉成數字
        return ws.get_all_records(numericise_ignore=["all"])

    def append_contact_request(self, user_id: str, content: str,
                               display_name: str = "") -> None:
        ws = self._get_worksheet(self.contact_worksheet_name, CONTACT_HEADERS)
        ws.append_row([_now_str(), user_id, content, display_name or ""],
                      value_input_option="RAW")

    def _delete_user_rows_in(self, ws, user_id: str) -> int:
        """刪工作表中 LINE User ID（第 2 欄）符合的列；由下往上刪連續區間。"""
        values = ws.get_all_values()
        targets = [i + 1 for i, row in enumerate(values)
                   if i > 0 and len(row) > 1 and str(row[1]).strip() == user_id]
        if not targets:
            return 0
        # 合併連續列成區間，由下往上刪，避免列號位移
        ranges = []
        start = prev = targets[0]
        for n in targets[1:]:
            if n == prev + 1:
                prev = n
            else:
                ranges.append((start, prev))
                start = prev = n
        ranges.append((start, prev))
        for start, end in reversed(ranges):
            ws.delete_rows(start, end)
        return len(targets)

    def delete_user_rows(self, user_id: str) -> Dict[str, int]:
        """「刪除我的資料」：刪保單明細與諮詢需求中該用戶的列，回傳筆數。"""
        policy_ws = self._get_worksheet(self.worksheet_name, HEADERS)
        contact_ws = self._get_worksheet(self.contact_worksheet_name, CONTACT_HEADERS)
        result = {
            "policy_rows": self._delete_user_rows_in(policy_ws, user_id),
            "contact_rows": self._delete_user_rows_in(contact_ws, user_id),
        }
        logger.info("Sheets 已刪除用戶列 user=%s %s", user_id, result)
        return result
