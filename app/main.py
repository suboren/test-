"""智慧保險 LINE 助理 Bot — FastAPI 進入點。

/callback（及相容別名 /webhook）只做簽章驗證與事件解析，立即回 200；實際處理
（呼叫 Gemini、Google Sheets）交給 BackgroundTasks 在背景執行緒進行，避免 LINE
webhook 逾時重送。

合併版說明：以 insurance-line-bot 版為主體（Gemini 條款問答、多保單路由、
Flex 選單、照片辨識建檔、保單健診），並保留先前部署版的關鍵字搜尋 fallback
（未設定 GEMINI_API_KEY 或 Gemini 呼叫失敗時，改以條款原文段落回覆）、
/webhook 路徑與 /health 健康檢查，讓既有 LINE webhook 設定不需變更。
"""
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import Dict, List, Optional
from urllib.parse import parse_qs

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse
from linebot.v3 import WebhookParser
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    ApiClient,
    ApiException,
    Configuration,
    MessagingApi,
    MessagingApiBlob,
    PushMessageRequest,
    ReplyMessageRequest,
    ShowLoadingAnimationRequest,
    TextMessage,
)
from linebot.v3.webhooks import (
    FollowEvent,
    ImageMessageContent,
    MessageEvent,
    PostbackEvent,
    TextMessageContent,
)

from app import config
from app.conversation_memory import ConversationMemoryManager
from app.flex_menus import attach_quick_reply, build_insurance_main_menu, build_policy_selector_menu
from app.insurance_ai import (
    ask_insurance_question_with_history,
    format_policy_extraction_message,
    parse_policy_image,
)
from app import checkup_guide
from app.checkup_chart import build_checkup_chart_card
from app.policy_analytics import format_user_summary_text, summarize_user_policies
from app.policy_checkup import generate_policy_checkup_guide
from app.pdf_search import extract_chunks, format_results, search as keyword_search
from app.policy_registry import PolicyRegistry
from app import preclaim
from app.db import db as flywheel_db
from app import notifications
from app.policy_sync import sync_policy_rows
from app.sheets_exporter import PolicySheetsExporter
from app.text_utils import to_line_text

logging.basicConfig(
    level=config.LOG_LEVEL,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("insurance-line-bot")

parser = WebhookParser(config.require_env("LINE_CHANNEL_SECRET"))
configuration = Configuration(access_token=config.require_env("LINE_CHANNEL_ACCESS_TOKEN"))

registry = PolicyRegistry(config.POLICY_CATALOG_PATH)
memory_manager = ConversationMemoryManager(max_turns=config.MEMORY_MAX_TURNS)
sheets_exporter: Optional[PolicySheetsExporter] = (
    PolicySheetsExporter() if config.GOOGLE_SHEET_ID else None
)

MENU_COMMANDS = {"選單", "功能", "主選單", "menu", "help", "幫助", "開始", "start"}
SELECT_COMMANDS = {"切換保單", "選擇保單", "保單列表"}
CLEAR_COMMANDS = {"忘記對話", "清除記憶", "重新開始"}
CHECKUP_COMMANDS = {"保單健診", "我的保單", "保單摘要", "保費統計"}
CANCEL_COMMANDS = {"取消", "不用了", "算了"}
TERMS_COMMANDS = {"條款查詢", "查條款"}
CONTACT_COMMANDS = {"找顧問", "聯絡顧問", "聯絡專人"}

LOADING_SECONDS = 60  # 5 的倍數，最多 60
CONTACT_WINDOW_SECONDS = 10 * 60
GENERIC_ERROR = "系統暫時忙碌，請稍後再試一次 🙏"


class PendingContactStore:
    """記錄「已按下聯絡專人、等待使用者回覆聯絡時段」的使用者。"""

    def __init__(self, ttl_seconds: int):
        self.ttl = ttl_seconds
        self._expires: Dict[str, float] = {}
        self._lock = threading.Lock()

    def add(self, user_id: str) -> None:
        with self._lock:
            self._expires[user_id] = time.time() + self.ttl

    def discard(self, user_id: str) -> None:
        with self._lock:
            self._expires.pop(user_id, None)

    def pop_if_active(self, user_id: str) -> bool:
        with self._lock:
            expires = self._expires.pop(user_id, None)
        return expires is not None and expires > time.time()


pending_contacts = PendingContactStore(CONTACT_WINDOW_SECONDS)

EVENT_DEDUPE_TTL_SECONDS = 60 * 60
QUESTION_DEDUPE_TTL_SECONDS = 30 * 60


class DedupeStore:
    """記住已處理的事件/問題，避免重複回覆同一內容。

    - LINE webhook 重送（redelivery）會帶相同 webhook_event_id，直接略過。
    - 同一使用者短時間內重複問同一問題，不再重傳整段回答。
    """

    def __init__(self, ttl_seconds: int, max_entries: int = 5000):
        self.ttl = ttl_seconds
        self.max_entries = max_entries
        self._seen: Dict[str, float] = {}
        self._lock = threading.Lock()

    def check_and_mark(self, key: str) -> bool:
        """第一次見到回傳 False 並記錄；TTL 內重複出現回傳 True。"""
        now = time.time()
        with self._lock:
            self._prune(now)
            if key in self._seen:
                return True
            self._seen[key] = now + self.ttl
            return False

    def discard(self, key: str) -> None:
        with self._lock:
            self._seen.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()

    def _prune(self, now: float) -> None:
        expired = [k for k, exp in self._seen.items() if exp <= now]
        for k in expired:
            del self._seen[k]
        while len(self._seen) >= self.max_entries:
            self._seen.pop(next(iter(self._seen)))


event_dedupe = DedupeStore(EVENT_DEDUPE_TTL_SECONDS)
question_dedupe = DedupeStore(QUESTION_DEDUPE_TTL_SECONDS)


def _normalize_question(text: str) -> str:
    return re.sub(r"[\s，。？！?.,、；;：:「」『』（）()]+", "", text).lower()


# ---------------------------------------------------------------- 共用工具
def _chat_id(event) -> Optional[str]:
    src = event.source
    return (
        getattr(src, "group_id", None)
        or getattr(src, "room_id", None)
        or getattr(src, "user_id", None)
    )


def _user_key(event) -> str:
    """記憶與鎖定保單的 key：優先用 user_id，群組中未授權時退回聊天室 id。"""
    return getattr(event.source, "user_id", None) or _chat_id(event) or "anonymous"


def _send(api: MessagingApi, event, messages: List) -> None:
    """優先 reply；reply token 逾時（處理太久）時改用 push 推給同一個聊天室。

    主要回覆呼叫端先以 attach_quick_reply() 附 Quick Reply 快捷按鈕：
    可點選、也可打字，雙模式並存（按鈕不攔截文字輸入）。
    """
    try:
        api.reply_message(ReplyMessageRequest(reply_token=event.reply_token, messages=messages))
    except ApiException as e:
        to = _chat_id(event)
        if e.status == 400 and to:
            logger.warning("reply 失敗（%s），改用 push 傳送", e.reason)
            api.push_message(PushMessageRequest(to=to, messages=messages))
        else:
            raise


def _start_loading(api: MessagingApi, event) -> None:
    """Loading 動畫只支援一對一聊天。"""
    if getattr(event.source, "type", "") != "user":
        return
    try:
        api.show_loading_animation(
            ShowLoadingAnimationRequest(chat_id=event.source.user_id, loading_seconds=LOADING_SECONDS)
        )
    except Exception:
        logger.debug("show_loading_animation 失敗", exc_info=True)


def _policy_label(policy: dict) -> str:
    return f"【{policy['insurer']} - {policy['name']}】"


# ---------------------------------------------------------------- 保單健診
# 速度優化：圖表先送、AI 建議背景 push；摘要 5 分鐘快取；Gemini 逾時用規則模板。
CHECKUP_CACHE_TTL = int(os.getenv("CHECKUP_CACHE_TTL", "300"))
CHECKUP_GEMINI_TIMEOUT = float(os.getenv("CHECKUP_GEMINI_TIMEOUT", "25"))
_checkup_cache: Dict[str, tuple] = {}
_checkup_cache_lock = threading.Lock()
_bg_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="checkup-bg")


def _invalidate_checkup_cache(user_id: Optional[str] = None) -> None:
    with _checkup_cache_lock:
        if user_id is None:
            _checkup_cache.clear()
        else:
            _checkup_cache.pop(user_id, None)


def _load_checkup_summary(user_id: str):
    """回傳 (summary, 錯誤訊息)；5 分鐘內同用戶用快取，不重讀 Sheets。"""
    now = time.monotonic()
    with _checkup_cache_lock:
        hit = _checkup_cache.get(user_id)
        if hit and now - hit[0] < CHECKUP_CACHE_TTL:
            logger.info("健診摘要快取命中 user=%s", user_id)
            return hit[1], None
    if not sheets_exporter:
        return None, "系統尚未設定 Google Sheets 試算表連線，暫時無法讀取您的保單紀錄。"
    t0 = time.perf_counter()
    try:
        all_rows = sheets_exporter.fetch_all_records()
    except Exception:
        logger.exception("讀取 Google Sheets 失敗")
        return None, "讀取保單試算表時發生錯誤，請稍後再試。"
    summary = summarize_user_policies(all_rows, target_user_id=user_id)
    logger.info("健診 Sheets 讀取耗時 %.2fs rows=%s", time.perf_counter() - t0, len(all_rows))
    with _checkup_cache_lock:
        _checkup_cache[user_id] = (now, summary)
    return summary, None


def _checkup_guide_with_timeout(summary) -> str:
    """Gemini 產生建議，逾時/失敗直接用規則式直接判斷模板，不拖住使用者。"""
    t0 = time.perf_counter()
    try:
        future = _bg_executor.submit(generate_policy_checkup_guide, summary)
        text = future.result(timeout=CHECKUP_GEMINI_TIMEOUT)
        logger.info("健診 Gemini 耗時 %.2fs", time.perf_counter() - t0)
        return text
    except FutureTimeout:
        logger.warning("健診 Gemini 逾時 %.0fs，改用規則模板", CHECKUP_GEMINI_TIMEOUT)
    except Exception:
        logger.exception("產生健診建議失敗，改用規則模板")
    return checkup_guide.rule_answer("gap", summary)


def _push_checkup_guide(api: MessagingApi, chat_id: Optional[str], summary) -> None:
    text = _checkup_guide_with_timeout(summary)
    if not chat_id:
        return
    t0 = time.perf_counter()
    try:
        api.push_message(PushMessageRequest(
            to=chat_id,
            messages=attach_quick_reply([TextMessage(text=to_line_text(text))])))
        logger.info("健診 AI 建議 push 耗時 %.2fs", time.perf_counter() - t0)
    except Exception:
        logger.exception("健診 AI 建議 push 失敗")


def _submit_background(fn, *args) -> None:
    _bg_executor.submit(fn, *args)


def _run_checkup(api: MessagingApi, event, user_id: str) -> None:
    """圖表卡片+問題卡先 reply，AI 建議背景產生後 push，不等 Gemini。"""
    _start_loading(api, event)
    t0 = time.perf_counter()
    summary, error = _load_checkup_summary(user_id)
    if error:
        _send(api, event, [TextMessage(text=error)])
        return
    if summary.matched_rows == 0:
        _send(api, event, [TextMessage(text=(
            "目前在系統中還找不到您的保單建檔紀錄喔！📋\n\n"
            "您可以先傳送清晰的「保單首頁」或「保障明細表」照片給我，"
            "我會自動幫您整理險種、保額並建檔，之後隨時輸入「保單健診」就能查看分析。"))])
        return
    try:
        summary_message = build_checkup_chart_card(summary)
    except Exception:
        logger.exception("健診圖表卡片建立失敗，改用純文字摘要")
        summary_message = TextMessage(text=to_line_text(format_user_summary_text(summary)))
    checkup_guide.sessions.reset(user_id)
    _send(api, event, attach_quick_reply([
        summary_message,
        checkup_guide.build_question_card(),
    ]))
    logger.info("健診圖表先送總耗時 %.2fs", time.perf_counter() - t0)
    _submit_background(_push_checkup_guide, api, _chat_id(event), summary)


def _build_checkup_messages(user_id: str) -> List:
    """相容舊呼叫：同步組裝（圖表、AI 建議、問題卡）。"""
    summary, error = _load_checkup_summary(user_id)
    if error:
        return [TextMessage(text=error)]
    if summary.matched_rows == 0:
        return [TextMessage(text="目前在系統中還找不到您的保單建檔紀錄喔！📋")]
    try:
        summary_message = build_checkup_chart_card(summary)
    except Exception:
        summary_message = TextMessage(text=to_line_text(format_user_summary_text(summary)))
    checkup_guide.sessions.reset(user_id)
    return [summary_message,
            TextMessage(text=to_line_text(_checkup_guide_with_timeout(summary))),
            checkup_guide.build_question_card()]


def _handle_checkup_question(api: MessagingApi, event, user_key: str, code: str) -> None:
    """點選健診問題（postback，不進文字 dedupe）：Sheets/DB 並行讀取。"""
    _start_loading(api, event)
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_summary = pool.submit(_load_checkup_summary, user_key)
        f_db = pool.submit(flywheel_db.user_policies, user_key)
        summary, error = f_summary.result()
        try:
            db_policies = f_db.result()
        except Exception:
            logger.exception("讀取 DB 保單失敗，健診問答改用 Sheets 摘要")
            db_policies = []
    logger.info("健診問答資料讀取（並行）耗時 %.2fs", time.perf_counter() - t0)
    if error:
        _send(api, event, [TextMessage(text=error)])
        return
    if summary.matched_rows == 0:
        _send(api, event, [TextMessage(text=(
            "目前還找不到您的保單建檔紀錄，先傳保單照片建檔，"
            "再輸入「保單健診」就能點選問題看要點喔！📋"))])
        return
    answer = checkup_guide.answer_question(code, summary, db_policies)
    asked = checkup_guide.sessions.mark_asked(user_key, code)
    _send(api, event, [
        TextMessage(text=to_line_text(answer)),
        checkup_guide.build_question_card(asked),
    ])


# ---------------------------------------------------------------- 事件處理
def handle_follow(api: MessagingApi, event: FollowEvent) -> None:
    _send(api, event, attach_quick_reply([
        TextMessage(
            text="您好！歡迎使用智慧保險助理，我可以幫您查詢保單條款、整理保單照片，並進行保單結構健診。"
        ),
        build_insurance_main_menu(),
    ]))


def _record_contact(user_id: str, content: str) -> None:
    if sheets_exporter:
        try:
            sheets_exporter.append_contact_request(user_id, content)
            return
        except Exception:
            logger.exception("寫入諮詢需求失敗")
    logger.info("專人諮詢需求 user=%s content=%s", user_id, content)


def _answer_question(api: MessagingApi, event: MessageEvent, user_key: str, question: str) -> None:
    _start_loading(api, event)

    policy, auto_switched = registry.route_question(user_key, question)
    if not policy:
        _send(
            api,
            event,
            [
                TextMessage(text="請問您想查詢哪一張保單的條款呢？請先點選下方商品，或在問題中註明保險公司與商品名稱："),
                build_policy_selector_menu(registry.policies.values()),
            ],
        )
        return

    policy_id = policy["policy_id"]
    memory_manager.sync_policy_context(user_key, policy_id)

    pdf_path = config.resolve_path(policy["pdf_path"])
    answer = None
    if config.gemini_configured():
        try:
            policy_file = registry.get_policy_file(policy_id)
            answer = ask_insurance_question_with_history(
                question=question,
                policy_file=policy_file,
                history=memory_manager.get_history(user_key),
                policy_meta=policy,
            )
        except FileNotFoundError:
            logger.error("條款 PDF 不存在：%s", policy.get("pdf_path"))
            _send(api, event, [TextMessage(text=f"{_policy_label(policy)} 的條款檔案尚未上架，請稍後再試或改選其他商品。")])
            return
        except Exception:
            logger.exception("Gemini 條款問答失敗，改用關鍵字搜尋")
            answer = None
    if not answer:
        if not pdf_path.exists():
            logger.error("條款 PDF 不存在：%s", policy.get("pdf_path"))
            _send(api, event, [TextMessage(text=f"{_policy_label(policy)} 的條款檔案尚未上架，請稍後再試或改選其他商品。")])
            return
        # 無 Gemini 金鑰或 AI 失敗：以條款原文關鍵字搜尋回覆，附來源與頁碼
        chunks = [c for c in extract_chunks(pdf_path.parent) if c.source == pdf_path.name]
        answer = format_results(question, keyword_search(question, chunks))
    memory_manager.append_turn(user_key, question, answer)

    if auto_switched:
        header = f"🔄 已自動為您切換至：{_policy_label(policy)}"
    else:
        header = f"📌 查詢依據：{_policy_label(policy)}"
    _send(api, event, attach_quick_reply([TextMessage(text=to_line_text(f"{header}\n\n{answer}"))]))


def _preclaim_policy_summary(user_key: str) -> str:
    if not sheets_exporter:
        return ""
    try:
        summary = summarize_user_policies(sheets_exporter.fetch_all_records(), target_user_id=user_key)
        return format_user_summary_text(summary) if summary.matched_rows else ""
    except Exception:
        logger.exception("理賠預審讀取保單摘要失敗")
        return ""


def _handle_preclaim_text(api: MessagingApi, event: MessageEvent, user_key: str, user_text: str) -> bool:
    """回傳 True 表示已由理賠預審流程處理。"""
    session = preclaim.sessions.get(user_key)
    if user_text == "查看診斷書重點翻譯":
        _send(api, event, [
            TextMessage(text="很多理賠卡關不是因為沒保，而是診斷證明書寫法太簡略或與保險定義有落差。\n針對您提到的治療項目，為您整理了與主治醫師溝通的診斷書重點翻譯："),
            preclaim.build_certificate_card((session or {}).get("detail", "")),
        ])
        return True
    if user_text == "就醫與出院準備清單":
        _send(api, event, [preclaim.build_action_card()])
        return True
    if preclaim.is_trigger(user_text) and not session:
        preclaim.sessions.start(user_key)
        _send(api, event, [TextMessage(text=preclaim.INTRO), preclaim.build_scenario_card()])
        return True
    if not session:
        return False
    if session["state"] == "awaiting_scenario":
        scenario = user_text.removeprefix("情境：").strip()
        preclaim.sessions.update(user_key, state="awaiting_detail", scenario=scenario)
        _send(api, event, [TextMessage(text=(
            f"收到，情境是「{scenario}」。\n"
            "請簡述您的預計治療項目、住院天數與預估自費金額"
            "（例如：預計做腹腔鏡膽囊切除，住 2 天，自費約 6 萬）。"))])
        return True
    if session["state"] == "awaiting_detail":
        _start_loading(api, event)
        est = preclaim.estimate_with_ai(session.get("scenario", ""), user_text,
                                        _preclaim_policy_summary(user_key))
        preclaim.sessions.update(user_key, state="estimated", detail=user_text)
        _record_contact(user_key, f"理賠預審：{session.get('scenario','')}／{user_text}")
        _run_flywheel_actions(flywheel_db.log_event(user_key, "preclaim_queried", payload={"scenario": session.get("scenario", ""), "detail": user_text}))
        _send(api, event, attach_quick_reply([
            preclaim.build_estimate_card(session.get("scenario", ""), user_text, est),
            TextMessage(text=preclaim.DISCLAIMER),
        ]))
        return True
    return False


REFERRAL_CODE_RE = re.compile(r"^推薦碼[\s:：]*([A-Za-z0-9]{4,10})$")
AGENT_SHARE_LINK = "https://line.me/R/ti/p/@335gqfcn"


def _sync_policies_from_sheets() -> Optional[dict]:
    """Sheets 保單明細同步進 DB；任一未設定回 None，失敗拋例外由呼叫端處理。"""
    if not flywheel_db.enabled or not sheets_exporter:
        return None
    return sync_policy_rows(flywheel_db, sheets_exporter.fetch_all_records())


def _handle_agent_commands(api: MessagingApi, event: MessageEvent, user_key: str,
                           user_text: str) -> bool:
    """顧問註冊/推薦碼/同步保單指令。回傳 True 表示已處理。"""
    if user_text == "同步保單":
        if not flywheel_db.enabled:
            _send(api, event, [TextMessage(text="資料庫尚未啟用，無法同步保單。")])
        elif not sheets_exporter:
            _send(api, event, [TextMessage(text="尚未設定 Google Sheets，無法同步保單。")])
        else:
            _start_loading(api, event)
            try:
                result = _sync_policies_from_sheets() or {}
                _invalidate_checkup_cache()
                _send(api, event, [TextMessage(text=(
                    f"✅ 保單同步完成：新增 {result.get('created', 0)} 筆、"
                    f"更新 {result.get('updated', 0)} 筆、略過 {result.get('skipped', 0)} 筆。\n"
                    "繳費/續保提醒將依同步後的資料推算。"))])
            except Exception:
                logger.exception("同步保單失敗")
                _send(api, event, [TextMessage(text="同步保單時發生錯誤，請稍後再試。")])
        return True

    if user_text == "顧問註冊" or user_text.startswith("顧問註冊 "):
        name = user_text.removeprefix("顧問註冊").strip()
        info = flywheel_db.register_agent(user_key, name)
        if not info:
            _send(api, event, [TextMessage(text="資料庫尚未啟用，顧問註冊暫時無法使用。")])
        else:
            _send(api, event, [TextMessage(text=(
                f"✅ 顧問註冊完成{'' if info['created'] else '（已更新）'}！\n"
                f"您的推薦碼：{info['referral_code']}\n\n"
                f"分享連結：{AGENT_SHARE_LINK}\n"
                f"請新朋友加好友後傳送「推薦碼 {info['referral_code']}」，"
                "系統會自動綁定為您的客戶並通知您。"))])
        return True

    if user_text == "我的推薦碼":
        info = flywheel_db.get_agent(user_key)
        if not flywheel_db.enabled:
            _send(api, event, [TextMessage(text="資料庫尚未啟用，推薦碼功能暫時無法使用。")])
        elif not info:
            _send(api, event, [TextMessage(text="您還不是顧問，輸入「顧問註冊」即可取得推薦碼。")])
        else:
            _send(api, event, [TextMessage(text=(
                f"您的推薦碼：{info['referral_code']}\n"
                f"分享連結：{AGENT_SHARE_LINK}\n"
                f"目前綁定客戶：{info['client_count']} 位"))])
        return True

    if user_text == "顧問清單":
        # 隱私：只顯示本人資料，不列出其他顧問
        info = flywheel_db.get_agent(user_key)
        if not flywheel_db.enabled:
            _send(api, event, [TextMessage(text="資料庫尚未啟用，顧問功能暫時無法使用。")])
        elif not info:
            _send(api, event, [TextMessage(text="您還不是顧問，輸入「顧問註冊」即可開始。")])
        else:
            _send(api, event, [TextMessage(text=(
                f"👨‍💼 顧問：{info['name']}\n"
                f"推薦碼：{info['referral_code']}\n"
                f"綁定客戶：{info['client_count']} 位"))])
        return True

    m = REFERRAL_CODE_RE.match(user_text)
    if m:
        result = flywheel_db.bind_referral(user_key, m.group(1))
        status = result.get("status")
        if status == "bound":
            _run_flywheel_actions(result.get("actions") or [])
            _send(api, event, [TextMessage(text=(
                f"✅ 已綁定專屬顧問：{result.get('agent_name', '顧問')}，"
                "之後有保障問題都可以直接在這裡詢問！"))])
        elif status == "already_bound":
            _send(api, event, [TextMessage(text=f"您已經綁定顧問 {result.get('agent_name', '')} 了喔！")])
        elif status == "self":
            _send(api, event, [TextMessage(text="這是您自己的推薦碼，請分享給朋友使用喔！")])
        elif status == "db_disabled":
            _send(api, event, [TextMessage(text="資料庫尚未啟用，推薦碼綁定暫時無法使用。")])
        else:
            _send(api, event, [TextMessage(text="找不到這個推薦碼，請確認後再輸入一次（格式：推薦碼 ABC123）。")])
        return True

    return False



def _clear_user_state(user_key: str) -> None:
    memory_manager.clear(user_key)
    pending_contacts.discard(user_key)
    question_dedupe.clear()
    preclaim.sessions.clear(user_key)
    checkup_guide.sessions.clear(user_key)


def _prompt_contact_advisor(api: MessagingApi, event) -> None:
    pending_contacts.add(_user_key(event))
    _send(api, event, [TextMessage(text=(
        "好的！👨‍💼 請直接回覆：\n"
        "• 您方便聯繫的時段\n"
        "• 想優先了解哪方面的保障\n\n"
        "（10 分鐘內回覆有效；輸入「取消」可略過）"
    ))])


def handle_text_message(api: MessagingApi, event: MessageEvent) -> None:
    user_key = _user_key(event)
    user_text = event.message.text.strip()

    if user_text.lower() in MENU_COMMANDS:
        _send(api, event, attach_quick_reply([build_insurance_main_menu()]))
        return

    if user_text in TERMS_COMMANDS:
        _send(api, event, attach_quick_reply([
            TextMessage(text="請先點選要查詢的保單商品，或直接打字問條款問題（註明保險公司）："),
            build_policy_selector_menu(registry.policies.values()),
        ]))
        return

    if user_text in CONTACT_COMMANDS:
        _prompt_contact_advisor(api, event)
        return

    if user_text in SELECT_COMMANDS:
        _send(api, event, [build_policy_selector_menu(registry.policies.values())])
        return

    if user_text in CLEAR_COMMANDS:
        _clear_user_state(user_key)
        _send(api, event, attach_quick_reply(
            [TextMessage(text="已為您清除先前的對話紀錄，我們重新開始查詢吧！")]))
        return

    if user_text in CHECKUP_COMMANDS:
        _run_checkup(api, event, user_key)
        return

    if _handle_agent_commands(api, event, user_key, user_text):
        return

    if _handle_preclaim_text(api, event, user_key, user_text):
        return

    if pending_contacts.pop_if_active(user_key):
        if user_text in CANCEL_COMMANDS:
            _send(api, event, [TextMessage(text="好的，已取消專人聯絡登記。")])
        else:
            _record_contact(user_key, user_text)
            _send(api, event, [TextMessage(text="✅ 已收到您的諮詢需求，專人會在您方便的時段與您聯繫！")])
        return

    dedupe_key = f"{user_key}:{_normalize_question(user_text)}"
    if question_dedupe.check_and_mark(dedupe_key):
        _send(api, event, [TextMessage(text="這個問題剛剛回答過了，請參考上一則回覆 🙏\n想查其他保單或換個問法，直接傳給我就可以。")])
        return
    try:
        _answer_question(api, event, user_key, user_text)
    except Exception:
        question_dedupe.discard(dedupe_key)  # 回答失敗時允許重問
        raise


def handle_postback(api: MessagingApi, event: PostbackEvent) -> None:
    user_key = _user_key(event)
    params = parse_qs(event.postback.data)
    action = params.get("action", [""])[0]

    if action == "start_preclaim":
        preclaim.sessions.start(user_key)
        _send(api, event, [TextMessage(text=preclaim.INTRO), preclaim.build_scenario_card()])
        return

    if action in ("ask_agent_preclaim", "notify_agent_care"):
        session = preclaim.sessions.get(user_key) or {}
        _record_contact(user_key, f"理賠預審顧問協助：{session.get('scenario','')}／{session.get('detail','')}")
        _send(api, event, [TextMessage(text="✅ 已通知專屬顧問，會盡快與您聯繫協助核對條款與文件。")])
        return

    if action == "run_policy_checkup":
        _run_checkup(api, event, user_key)
        return

    if action == "terms_query":
        _send(api, event, attach_quick_reply([
            TextMessage(text="請先點選要查詢的保單商品，或直接打字問條款問題（註明保險公司）："),
            build_policy_selector_menu(registry.policies.values()),
        ]))
        return

    if action in ("sync_policies", "register_agent", "my_referral"):
        text = {"sync_policies": "同步保單", "register_agent": "顧問註冊",
                "my_referral": "我的推薦碼"}[action]
        _handle_agent_commands(api, event, user_key, text)
        return

    if action == "clear_memory":
        _clear_user_state(user_key)
        _send(api, event, attach_quick_reply(
            [TextMessage(text="已為您清除先前的對話紀錄，我們重新開始查詢吧！")]))
        return

    if action == "checkup_q":
        _handle_checkup_question(api, event, user_key, params.get("q", [""])[0])
        return

    if action == "show_policy_selector":
        _send(api, event, [build_policy_selector_menu(registry.policies.values())])
        return

    if action == "select_policy":
        policy_id = params.get("policy_id", [""])[0]
        selected = registry.set_user_policy(user_key, policy_id)
        if selected:
            memory_manager.sync_policy_context(user_key, policy_id)
            reply_text = (
                f"✅ 已為您鎖定商品：\n{_policy_label(selected)}\n\n"
                "現在您可以直接詢問這張保單的任何條款細節。"
            )
        else:
            reply_text = "找不到該保單資料，請重新選擇。"
    elif action == "guide_upload_policy":
        reply_text = (
            "📸 保單拍照上傳小提醒：\n"
            "1. 請拍攝或選擇「保單首頁／保障明細表」。\n"
            "2. 盡量保持光線充足、文字清晰，避免反光遮擋保額數字。\n"
            "3. 建議上傳前先將「身分證字號」與「聯絡地址」遮蔽。\n\n"
            "準備好後直接傳送圖片給我即可！"
        )
    elif action == "contact_advisor":
        _prompt_contact_advisor(api, event)
        return
    else:
        reply_text = "收到您的操作指令，請問有什麼我可以協助您的嗎？"

    _send(api, event, [TextMessage(text=reply_text)])


def handle_image_message(api: MessagingApi, blob_api: MessagingApiBlob, event: MessageEvent) -> None:
    _start_loading(api, event)
    user_key = _user_key(event)

    if not config.gemini_configured():
        _send(api, event, [TextMessage(text=(
            "已收到保單照片 📸\n"
            "AI 照片辨識尚未啟用（待設定 GEMINI_API_KEY），本次未建檔、系統也不保存照片本身。\n"
            "條款查詢與選單功能可正常使用，輸入「選單」查看。"
        ))])
        return

    try:
        image_bytes = blob_api.get_message_content(message_id=event.message.id)
        extraction = parse_policy_image(image_bytes)
    except Exception:
        logger.exception("保單圖片解析失敗")
        _send(api, event, [TextMessage(text="保單圖片解析時發生錯誤，請確認圖片清晰後再試一次。")])
        return

    saved_rows = 0
    sheet_failed = False
    if sheets_exporter and extraction.is_insurance_document:
        try:
            saved_rows = sheets_exporter.append_policy_extraction(extraction=extraction, user_id=user_key)
        except Exception:
            logger.exception("Google Sheets 寫入失敗")
            sheet_failed = True

    if saved_rows > 0:
        _invalidate_checkup_cache(user_key)
    reply_text = format_policy_extraction_message(extraction, saved_rows=saved_rows)
    if saved_rows > 0:
        reply_text += "\n\n💡 輸入「保單健診」即可查看您目前的總保費與保障結構分析。"
    elif sheet_failed:
        reply_text += "\n\n⚠️ 本次結果寫入試算表失敗，尚未建檔，請稍後重新上傳。"

    _send(api, event, [TextMessage(text=to_line_text(reply_text))])


def _log_flywheel_event(event) -> None:
    """把事件寫入資料庫飛輪並執行事件型規則的推播動作（無 DB 時 no-op）。"""
    if not flywheel_db.enabled:
        return
    user_key = _user_key(event)
    try:
        if isinstance(event, FollowEvent):
            actions = flywheel_db.log_event(user_key, "follow")
        elif isinstance(event, MessageEvent) and isinstance(event.message, ImageMessageContent):
            actions = flywheel_db.log_event(user_key, "ocr_uploaded")
        elif isinstance(event, MessageEvent) and isinstance(event.message, TextMessageContent):
            text = event.message.text.strip()
            if text in CHECKUP_COMMANDS:
                actions = flywheel_db.log_event(user_key, "calc_completed")
            elif "旅平" in text:
                actions = flywheel_db.log_event(user_key, "menu_clicked", "travel_helper")
            else:
                actions = flywheel_db.log_event(user_key, "question_asked")
        else:
            actions = []
        _run_flywheel_actions(actions)
    except Exception:
        logger.exception("飛輪事件處理失敗")


def _run_flywheel_actions(actions) -> None:
    """執行飛輪推播。注意 LINE push 免費額度每月 200 則（reply 不計）。"""
    if not actions:
        return
    with ApiClient(configuration) as api_client:
        api = MessagingApi(api_client)
        for a in actions:
            if a.get("type") == "welcome_agent_card" and a.get("to"):
                a = {**a, "type": "send_user",
                     "text": f"歡迎加入！您的專屬顧問是 {a.get('agent_name', '顧問')}，"
                             "有任何保障問題都可以直接在這裡詢問。"}
            if a.get("type") not in ("notify_agent", "send_user") or not a.get("to"):
                continue
            # R02：只在此時呼叫 Gemini 產生開場白/缺口摘要，失敗用模板不擋通知
            if (a.get("flex") or {}).get("kind") == "r02_agent_alert" and "icebreaker" not in a:
                summary = _preclaim_policy_summary(a.get("user_line_id", "")) or \
                    flywheel_db.user_policy_summary(a.get("user_line_id", ""))
                a["icebreaker"], a["gap_summary"] = notifications.generate_icebreaker(
                    a.get("event_type", ""), a.get("lead_score", 0), summary)
            flex_msg = notifications.build_flex_for_action(a)
            sent_ok = False
            if flex_msg is not None:
                try:
                    api.push_message(PushMessageRequest(to=a["to"], messages=[flex_msg]))
                    sent_ok = True
                except Exception:
                    logger.exception("Flex 推播失敗，改用純文字")
            if not sent_ok and a.get("text"):
                try:
                    api.push_message(PushMessageRequest(
                        to=a["to"], messages=[TextMessage(text=a["text"])]))
                except Exception:
                    logger.exception("飛輪推播失敗")


def _dispatch(api: MessagingApi, blob_api: MessagingApiBlob, event) -> None:
    event_id = getattr(event, "webhook_event_id", None)
    if event_id and event_dedupe.check_and_mark(str(event_id)):
        logger.info("略過重複 webhook 事件 %s", event_id)
        return
    _log_flywheel_event(event)
    if isinstance(event, FollowEvent):
        handle_follow(api, event)
    elif isinstance(event, MessageEvent):
        if isinstance(event.message, TextMessageContent):
            handle_text_message(api, event)
        elif isinstance(event.message, ImageMessageContent):
            handle_image_message(api, blob_api, event)
        else:
            _send(api, event, [TextMessage(text="目前支援文字提問與保單照片喔！輸入「選單」可查看所有功能。")])
    elif isinstance(event, PostbackEvent):
        handle_postback(api, event)


def process_events(events: list) -> None:
    with ApiClient(configuration) as api_client:
        api = MessagingApi(api_client)
        blob_api = MessagingApiBlob(api_client)
        for event in events:
            try:
                _dispatch(api, blob_api, event)
            except Exception:
                logger.exception("處理事件失敗：%s", type(event).__name__)
                if getattr(event, "reply_token", None):
                    try:
                        _send(api, event, [TextMessage(text=GENERIC_ERROR)])
                    except Exception:
                        logger.exception("錯誤訊息回覆失敗")


# ---------------------------------------------------------------- FastAPI
app = FastAPI(title="Insurance LINE Bot")
try:
    flywheel_db.init()
except Exception:
    logger.exception("資料庫初始化失敗，Bot 以試算表模式運作")


@app.get("/")
def root():
    return {"service": "insurance-line-bot", "status": "ok"}


@app.get("/health")
@app.get("/healthz")
def health():
    return {
        "status": "ok",
        "policies": len(registry.policies),
        "sheets": bool(sheets_exporter),
        "gemini": config.gemini_configured(),
        "db": flywheel_db.enabled,
    }


@app.post("/cron/automation")
async def cron_automation(x_cron_token: Optional[str] = Header(None, alias="X-Cron-Token")):
    """Cloud Scheduler 每日呼叫：評估 R05–R08 並推播。"""
    if not config.CRON_TOKEN or x_cron_token != config.CRON_TOKEN:
        raise HTTPException(status_code=403, detail="Forbidden")
    synced = None
    try:
        synced = _sync_policies_from_sheets()
        _invalidate_checkup_cache()
    except Exception:
        logger.exception("cron 同步保單失敗，繼續評估規則")
    actions = flywheel_db.evaluate_cron_rules()
    _run_flywheel_actions(actions)
    return {"actions": len(actions), "synced": synced}


@app.post("/callback", response_class=PlainTextResponse)
@app.post("/webhook", response_class=PlainTextResponse)
async def callback(
    request: Request,
    background_tasks: BackgroundTasks,
    x_line_signature: Optional[str] = Header(None, alias="X-Line-Signature"),
):
    if not x_line_signature:
        raise HTTPException(status_code=400, detail="Missing X-Line-Signature")

    body_text = (await request.body()).decode("utf-8")
    try:
        events = parser.parse(body_text, x_line_signature)
    except InvalidSignatureError:
        raise HTTPException(status_code=400, detail="Invalid signature")

    if events:
        background_tasks.add_task(process_events, events)
    return "OK"
