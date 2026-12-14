"""LINE 事件處理：文字指令、條款查詢、保單健診、照片建檔。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings, mask_user_id
from .line_client import LineClient, text_message
from .pdf_search import Chunk, extract_chunks, format_results, search
from .sheets import SheetsAppender

logger = logging.getLogger(__name__)

TAIPEI = ZoneInfo("Asia/Taipei")

MENU_TEXT = (
    "您好，我是保險小幫手，可以協助您：\n"
    "1. 條款查詢：直接輸入關鍵字，或輸入「查詢 住院」\n"
    "2. 保單健診：輸入「保單健診」，我會一步步詢問\n"
    "3. 照片建檔：直接傳送保單照片給我\n"
    "4. 選單：輸入「幫助」隨時查看本說明"
)

PHOTO_INSTRUCTIONS = (
    "照片建檔方式：直接在這個聊天室傳送保單照片即可。\n"
    "我會記錄照片的建檔時間與基本資訊並回覆確認；"
    "預設不會保存照片本身，請勿傳送身分證等敏感證件照片。"
)

NO_PDF_TEXT = (
    "目前還沒有上傳保險條款 PDF，暫時無法查詢條款。\n"
    "管理者完成部署步驟 6（將兩份條款 PDF 放到 data/pdfs/ 並重新部署）後，"
    "就可以用關鍵字查詢了。\n"
    "其他功能仍可使用：輸入「保單健診」或直接傳送保單照片。"
)

HEALTH_CHECK_QUESTIONS = [
    "保單健診開始（隨時輸入「取消」結束）。\n第 1 題：您的年齡區間是？（例如 30-39 歲）",
    "第 2 題：目前已有的保障有哪些？（例如醫療險、壽險、意外險；沒有請填「無」）",
    "第 3 題：您最擔心的風險是什麼？（例如住院醫療、重大疾病、收入中斷）",
    "第 4 題：每月可接受的保費預算大約多少？（例如 3000 元）",
]

ReplySender = Callable[[str, list[dict[str, Any]]], None]
ChunksProvider = Callable[[], list[Chunk]]


class BotHandler:
    """處理 LINE webhook 事件；所有外部相依皆可注入以便測試。"""

    def __init__(
        self,
        settings: Settings,
        line_client: LineClient | None = None,
        sheets: SheetsAppender | None = None,
        reply_sender: ReplySender | None = None,
        chunks_provider: ChunksProvider | None = None,
    ) -> None:
        self._settings = settings
        self._line_client = line_client or LineClient(
            settings.line_channel_access_token
        )
        self._sheets = sheets
        self._reply_sender = reply_sender or self._line_client.reply
        self._chunks_provider = chunks_provider or self._load_chunks
        self._chunks_cache: list[Chunk] | None = None
        self._chunks_signature: tuple[tuple[str, float], ...] = ()
        # 保單健診進行中狀態：user_id -> (題號, 已收集答案)
        self._health_sessions: dict[str, tuple[int, list[str]]] = {}

    # ---- 條款 PDF 載入（檔案有變動時自動重新載入） ----
    def _load_chunks(self) -> list[Chunk]:
        pdf_dir: Path = self._settings.pdf_dir
        signature: tuple[tuple[str, float], ...] = ()
        if pdf_dir.is_dir():
            signature = tuple(
                sorted(
                    (p.name, p.stat().st_mtime) for p in pdf_dir.glob("*.pdf")
                )
            )
        if self._chunks_cache is None or signature != self._chunks_signature:
            self._chunks_cache = extract_chunks(pdf_dir)
            self._chunks_signature = signature
        return self._chunks_cache

    # ---- 事件入口 ----
    def handle_events(self, events: list[dict[str, Any]]) -> None:
        for event in events:
            try:
                self._handle_event(event)
            except Exception as exc:  # noqa: BLE001 - 單一事件失敗不影響其他事件
                logger.warning("處理 LINE 事件失敗：%s", type(exc).__name__)

    def _handle_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type", "")
        reply_token = event.get("replyToken", "")
        user_id = (event.get("source") or {}).get("userId", "")
        logger.info(
            "收到 LINE 事件 type=%s user=%s",
            event_type,
            mask_user_id(user_id) if user_id else "-",
        )

        if event_type == "follow":
            self._reply(reply_token, MENU_TEXT)
            return
        if event_type != "message":
            return

        message = event.get("message") or {}
        message_type = message.get("type", "")
        if message_type == "text":
            self._handle_text(
                reply_token, user_id, (message.get("text") or "").strip()
            )
        elif message_type == "image":
            self._handle_image(reply_token, user_id, message.get("id", ""))

    def _reply(self, reply_token: str, text: str) -> None:
        if reply_token:
            self._reply_sender(reply_token, [text_message(text)])

    # ---- 文字訊息 ----
    def _handle_text(self, reply_token: str, user_id: str, text: str) -> None:
        if not text:
            self._reply(reply_token, MENU_TEXT)
            return

        lowered = text.lower()
        if lowered in {"幫助", "help", "選單", "menu", "開始", "start"}:
            self._reply(reply_token, MENU_TEXT)
            return
        if text in {"照片建檔", "建檔"}:
            self._reply(reply_token, PHOTO_INSTRUCTIONS)
            return
        if text == "取消" and user_id in self._health_sessions:
            del self._health_sessions[user_id]
            self._reply(reply_token, "已取消保單健診。輸入「幫助」查看其他功能。")
            return
        if text == "保單健診":
            self._health_sessions[user_id] = (0, [])
            self._reply(reply_token, HEALTH_CHECK_QUESTIONS[0])
            return
        if user_id in self._health_sessions:
            self._continue_health_check(reply_token, user_id, text)
            return

        # 條款查詢：「查詢 X」「條款 X」或直接輸入關鍵字
        query = text
        for prefix in ("查詢", "條款"):
            if text.startswith(prefix):
                query = text[len(prefix) :].strip(" ：:") or text
                break
        chunks = self._chunks_provider()
        if not chunks:
            self._reply(reply_token, NO_PDF_TEXT)
            return
        self._reply(reply_token, format_results(query, search(query, chunks)))

    def _continue_health_check(
        self, reply_token: str, user_id: str, answer: str
    ) -> None:
        step, answers = self._health_sessions[user_id]
        answers = [*answers, answer]
        next_step = step + 1
        if next_step < len(HEALTH_CHECK_QUESTIONS):
            self._health_sessions[user_id] = (next_step, answers)
            self._reply(reply_token, HEALTH_CHECK_QUESTIONS[next_step])
            return

        del self._health_sessions[user_id]
        labels = ["年齡區間", "已有保障", "最擔心風險", "每月預算"]
        summary_lines = ["保單健診資料已收集完成："]
        summary_lines.extend(
            f"- {label}：{value}" for label, value in zip(labels, answers)
        )
        recorded = self._append_sheet_row(
            [
                "保單健診",
                datetime.now(TAIPEI).isoformat(timespec="seconds"),
                mask_user_id(user_id),
                *answers,
            ]
        )
        if recorded:
            summary_lines.append("紀錄已寫入 Google 試算表，顧問會再與您聯繫。")
        else:
            summary_lines.append(
                "（試算表尚未設定，本次僅在此對話彙整，未寫入試算表。）"
            )
        summary_lines.append("※ 本健診為初步整理，不構成投保建議。")
        self._reply(reply_token, "\n".join(summary_lines))

    # ---- 圖片訊息（照片建檔） ----
    def _handle_image(
        self, reply_token: str, user_id: str, message_id: str
    ) -> None:
        metadata: dict[str, Any] = {}
        if self._line_client.configured and message_id:
            metadata = self._line_client.fetch_content_metadata(message_id)

        recorded = self._append_sheet_row(
            [
                "照片建檔",
                datetime.now(TAIPEI).isoformat(timespec="seconds"),
                mask_user_id(user_id),
                message_id,
                metadata.get("content_type", ""),
                metadata.get("size_bytes") or "",
            ]
        )
        if recorded:
            text = (
                "已收到保單照片，建檔紀錄已寫入 Google 試算表。\n"
                "基於隱私，系統預設不保存照片本身，僅記錄建檔時間與基本資訊。"
            )
        else:
            text = (
                "已收到保單照片。\n"
                "目前試算表建檔尚未設定（選用步驟 10–11），"
                "本次僅確認收到，未寫入試算表；系統預設不保存照片本身。"
            )
        self._reply(reply_token, text)

    def _append_sheet_row(self, row: list[Any]) -> bool:
        if self._sheets is None:
            return False
        return self._sheets.append_row(row)
