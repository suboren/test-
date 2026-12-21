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
from urllib.parse import parse_qs, quote

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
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
from app import menu_registry
from app.flex_menus import (
    attach_quick_reply,
    build_claim_guide_card,
    build_insurance_main_menu,
    build_my_policies_card,
    build_policy_selector_menu,
)
from app.insurance_ai import (
    ask_insurance_question_with_history,
    format_policy_extraction_message,
    parse_policy_image,
)
from app import checkup_guide
from app.text_utils import strip_number_prefix
from app.checkup_chart import build_checkup_chart_card
from app.insurance_ai import mask_policy_number
from app.policy_analytics import format_user_summary_text, summarize_user_policies
from app.policy_checkup import generate_policy_checkup_guide
from app.pdf_search import extract_chunks, format_results, search as keyword_search
from app.policy_registry import PolicyRegistry
from app import preclaim
from app import preclaim_calc
from app import product_catalog
from app import policy_planning
from app import insurance_education
from app import premium_checkup
from app import family_policies
from app import claim_pack
from app import deidentify
from app import benefit_summary as benefit_summary_mod
from app import intent_gate
from app import premium_rates
from app.product_compare import handler as compare_handler
from app import personal_query
from app import plain_reply
from app.reply_pack import coalesce_messages
from app import privacy
from app import privacy_deletion
from app import quick_checkup
from app.db import db as flywheel_db
from app import notifications
from app.policy_sync import rows_from_db_policies, sync_policy_rows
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
CHECKUP_COMMANDS = {"保單健診", "保單摘要", "保費統計"}
# 「我的保單」V2.1 改進我的保單卡（卡內有保單健診按鈕），見 menu_registry.TEXT_ACTION_MAP
CANCEL_COMMANDS = {"取消", "不用了", "算了"}
TERMS_COMMANDS = {"條款查詢", "查條款", "查商品條款"}
CONTACT_COMMANDS = {"找顧問", "聯絡顧問", "聯絡專人"}
PRIVACY_COMMANDS = {"隱私權", "隱私告知", "個資告知"}
DISCLAIMER_COMMANDS = {"免責聲明", "法律聲明", "法律免責聲明"}
CONSENT_COMMANDS = {"我同意", "同意"}
DELETE_DATA_COMMANDS = {"刪除我的資料", "刪除資料"}
TERMS_VERSION_COMMANDS = {"條款版本", "條款更新日期"}
QUOTA_COMMANDS = {"額度", "推播額度"}
INVITE_COMMANDS = {"產生邀請碼", "新增顧問邀請碼", "顧問邀請碼"}

# LINE 圖文選單只在手機 App 顯示；平板/電腦改用網頁選單頁，點格子以
# oaMessage 連結把指令帶回 Carol 聊天室送出。
WEB_MENU_URL = "https://insurance-line-bot-awf53zwipa-de.a.run.app/menu"
# V2.1 六格，由 Menu Registry 生成（圖示/標籤/副標/粉彩色），
# oaMessage 送標籤文字回聊天室，走文字指令同一 Router。
WEB_MENU_ITEMS = [
    (menu["emoji"], menu["label"], menu["subtitle"], menu["color"])
    for menu in menu_registry.MENUS
]


def _web_menu_link_message() -> TextMessage:
    return TextMessage(text=(
        "🖥️ 平板/電腦沒有圖文選單，可開網頁選單點選功能：\n"
        f"{WEB_MENU_URL}"
    ))


def build_web_menu_html() -> str:
    cards = []
    for icon, command, subtitle, color in WEB_MENU_ITEMS:
        href = f"https://line.me/R/oaMessage/@335gqfcn/?{quote(command, safe='')}"
        cards.append(
            f'<a class="card" style="background:{color}" href="{href}">'
            f'<span class="icon" aria-hidden="true">{icon}</span>'
            f'<span class="title">{command}</span>'
            f'<span class="subtitle">{subtitle}</span></a>'
        )
    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Carol 功能選單</title>
<style>
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; padding: 28px 18px 40px; background: #FFF6EA;
         font-family: "PingFang TC", "Microsoft JhengHei", "Noto Sans TC", sans-serif;
         color: #3D3428; }}
  main {{ max-width: 880px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px; text-align: center; font-size: clamp(26px, 5vw, 38px); }}
  .hint {{ margin: 0 0 24px; text-align: center; color: #7A6F5F; font-size: 15px; }}
  .grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 16px; }}
  .card {{ display: flex; flex-direction: column; align-items: center; gap: 6px;
           padding: 30px 12px 24px; border-radius: 24px; text-decoration: none;
           color: inherit; box-shadow: 0 4px 14px rgba(120, 90, 40, .12);
           transition: transform .15s ease, box-shadow .15s ease; }}
  .card:hover, .card:focus-visible {{ transform: translateY(-3px);
           box-shadow: 0 8px 20px rgba(120, 90, 40, .18); outline: none; }}
  .icon {{ font-size: 44px; line-height: 1.2; }}
  .title {{ font-size: clamp(20px, 3.4vw, 28px); font-weight: 700; }}
  .subtitle {{ font-size: 14px; color: #8A7D6B; }}
  @media (max-width: 560px) {{
    .grid {{ grid-template-columns: repeat(2, 1fr); gap: 12px; }}
    .card {{ padding: 22px 8px 18px; border-radius: 20px; }}
    .icon {{ font-size: 36px; }}
  }}
</style>
</head>
<body>
<main>
  <h1>🛡️ Carol 功能選單</h1>
  <p class="hint">點一格，就會回到 LINE 送出指令（手機、平板、電腦都可以）</p>
  <nav class="grid" aria-label="功能選單">
    {''.join(cards)}
  </nav>
</main>
</body>
</html>"""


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

    def is_active(self, user_id: str) -> bool:
        with self._lock:
            expires = self._expires.get(user_id)
        return expires is not None and expires > time.time()


pending_contacts = PendingContactStore(CONTACT_WINDOW_SECONDS)

# ---------------------------------------------------------------- 隱私同意
# 同意狀態存 DB consents 表；記憶體集合是快取 + DB 未啟用時的暫存
# （DB 未啟用重啟後需重新同意，正式環境 DB 已啟用不受影響）。
_consent_memory: set = set()
_consent_lock = threading.Lock()


def _has_consent(user_key: str) -> bool:
    with _consent_lock:
        if user_key in _consent_memory:
            return True
    try:
        if flywheel_db.has_consent(user_key):
            with _consent_lock:
                _consent_memory.add(user_key)
            return True
    except Exception:
        logger.exception("查詢同意狀態失敗")
    return False


def _record_consent(user_key: str) -> None:
    with _consent_lock:
        _consent_memory.add(user_key)
    try:
        flywheel_db.record_consent(user_key, privacy.PRIVACY_VERSION)
    except Exception:
        logger.exception("記錄同意失敗（記憶體已記錄）")


def _require_consent(api: MessagingApi, event, user_key: str, feature: str) -> bool:
    """個資功能攔截：未同意送告知卡並回 False；已同意回 True。"""
    if _has_consent(user_key):
        return True
    _send(api, event, [
        TextMessage(text=f"「{feature}」會用到您的個人資料，請先閱讀並同意隱私告知 🙏\n"
                         "公開條款查詢不受影響，可直接提問。"),
        privacy.build_privacy_card(consented=False),
    ])
    return False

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
    """記憶與鎖定保單的 key：優先用 user_id，群組中未授權時退回聊天室 id。

    LINE userId 對每位好友唯一（同一官方帳號下），健診/保障彙總/保單
    全部以它為鍵隔離：A 好友查不到 B 好友的資料。
    """
    return getattr(event.source, "user_id", None) or _chat_id(event) or "anonymous"


def _is_identified_user(event) -> bool:
    """事件是否帶好友 userId。群組/聊天室未授權時只有聊天室 id，
    不能拿來查個人資料（會變成全群共用一份），須請好友私訊 Carol。"""
    return bool(getattr(event.source, "user_id", None))


def _require_identified(api: MessagingApi, event, feature: str) -> bool:
    if _is_identified_user(event):
        return True
    _send(api, event, attach_quick_reply([TextMessage(text=(
        f"「{feature}」是個人資料，請在一對一聊天室私訊 Carol 使用，"
        "我才能確認是哪位好友的資料、也不會讓群組其他人看到 🙏"))]))
    return False


# ---------------------------------------------------------------- 顯示名稱
# 辨識健診資料是哪位好友的：LINE profile 顯示名稱，1 小時快取；
# 已同意隱私告知才寫入 DB users.display_name（同意前不建 users 列）。
PROFILE_CACHE_TTL = 60 * 60
_profile_cache: Dict[str, tuple] = {}
_profile_cache_lock = threading.Lock()


def _cached_display_name(user_key: str) -> str:
    with _profile_cache_lock:
        hit = _profile_cache.get(user_key)
    if hit and time.time() - hit[0] < PROFILE_CACHE_TTL:
        return hit[1]
    try:
        return flywheel_db.get_display_name(user_key) or ""
    except Exception:
        return ""


def _display_name(api: MessagingApi, event, user_key: str) -> str:
    """好友 LINE 顯示名稱；取不到回空字串（呈現時用「您」），不擋功能。"""
    if not _is_identified_user(event):
        return ""
    with _profile_cache_lock:
        hit = _profile_cache.get(user_key)
    if hit and time.time() - hit[0] < PROFILE_CACHE_TTL:
        return hit[1]
    name = ""
    try:
        source = event.source
        if getattr(source, "type", "") == "group" and \
                getattr(source, "group_id", None) and \
                hasattr(api, "get_group_member_profile"):
            profile = api.get_group_member_profile(source.group_id, user_key)
        elif getattr(source, "type", "") == "room" and \
                getattr(source, "room_id", None) and \
                hasattr(api, "get_room_member_profile"):
            profile = api.get_room_member_profile(source.room_id, user_key)
        elif hasattr(api, "get_profile"):
            profile = api.get_profile(user_key)
        else:
            profile = None
        name = (getattr(profile, "display_name", "") or "").strip()
    except Exception:
        logger.debug("取得 LINE 顯示名稱失敗 user=%s", user_key, exc_info=True)
    if not name:
        name = _cached_display_name(user_key)
    if name:
        with _profile_cache_lock:
            _profile_cache[user_key] = (time.time(), name)
        if _has_consent(user_key):
            try:
                flywheel_db.set_display_name(user_key, name)
            except Exception:
                logger.debug("寫入顯示名稱失敗", exc_info=True)
    return name


# 一輪一包（Lin 2026-12-17）：同一事件只送一則，送完等好友回覆，
# 不連續轟炸、不主動追問。守衛以 webhook_event_id/reply_token 計，
# 同一事件第二次 _send 直接略過並記錄（呼叫端應把內容併入第一包）。
_SENT_EVENT_TTL = 10 * 60
_sent_events: Dict[str, float] = {}
_sent_events_lock = threading.Lock()


def _claim_event_send(event) -> bool:
    key = str(getattr(event, "webhook_event_id", "") or
              getattr(event, "reply_token", "") or id(event))
    now = time.time()
    with _sent_events_lock:
        for k in [k for k, exp in _sent_events.items() if exp <= now]:
            _sent_events.pop(k, None)
        if key in _sent_events:
            return False
        _sent_events[key] = now + _SENT_EVENT_TTL
    return True


def _send(api: MessagingApi, event, messages: List) -> None:
    """一輪只送一包：多物件先合併成一則（文字併入卡片/多卡 carousel），
    同一事件重複送出略過。優先 reply；token 逾時改 push 同一聊天室。
    Quick Reply 附在合併後唯一一則上，好友點選再進下一步。"""
    if not messages:
        return
    if not _claim_event_send(event):
        logger.warning("同一事件已回覆過，略過第二包訊息（等好友回覆）")
        return
    messages = coalesce_messages(messages)
    try:
        api.reply_message(ReplyMessageRequest(reply_token=event.reply_token, messages=messages))
    except ApiException as e:
        to = _chat_id(event)
        if e.status == 400 and to:
            logger.warning("reply 失敗（%s），改用 push 傳送", e.reason)
            api.push_message(PushMessageRequest(to=to, messages=messages))
            flywheel_db.record_push("high", "reply_fallback", to)
        else:
            raise


def _push_message(api: MessagingApi, to: str, messages: List,
                  priority: str = "high", kind: str = "") -> bool:
    """push 前檢查每月額度（PUSH_MONTHLY_LIMIT，預設 200）：
    低優先（行銷喚醒/旅平卡位）接近上限先停，保留給繳費提醒/顧問警報。
    額度不足回 False 不送出；送出成功回 True。"""
    if not flywheel_db.try_reserve_push(priority, kind, to, config.PUSH_MONTHLY_LIMIT):
        logger.warning("推播額度不足，略過 kind=%s priority=%s to=%s", kind, priority, to)
        return False
    api.push_message(PushMessageRequest(to=to,
                                        messages=coalesce_messages(messages)))
    return True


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
# 速度優化：摘要 5 分鐘快取；健診一輪一包，不背景 push 第二包。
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
    """回傳 (summary, 錯誤訊息)；5 分鐘內同用戶用快取。

    讀取順序：DB policies 優先（Sheets 是建檔來源與備份，cron/手動同步進 DB，
    照片建檔也會即時同步該筆）；DB 無資料或未啟用才 fallback 讀 Sheets。
    兩路徑都還原成 Sheets 列格式走同一彙總口徑。
    """
    now = time.monotonic()
    with _checkup_cache_lock:
        hit = _checkup_cache.get(user_id)
        if hit and now - hit[0] < CHECKUP_CACHE_TTL:
            logger.info("健診摘要快取命中 user=%s", user_id)
            return hit[1], None
    summary = None
    if flywheel_db.enabled:
        t0 = time.perf_counter()
        try:
            db_rows = rows_from_db_policies(flywheel_db.user_policies(user_id), user_id)
        except Exception:
            logger.exception("讀取 DB 保單失敗，健診改讀 Sheets")
            db_rows = []
        if db_rows:
            summary = summarize_user_policies(db_rows, target_user_id=user_id)
            logger.info("健診 DB 讀取耗時 %.2fs rows=%s", time.perf_counter() - t0, len(db_rows))
    if summary is None:
        if not sheets_exporter:
            if flywheel_db.enabled:
                summary = summarize_user_policies([], target_user_id=user_id)
            else:
                return None, "系統尚未設定 Google Sheets 試算表連線，暫時無法讀取您的保單紀錄。"
        else:
            t0 = time.perf_counter()
            try:
                all_rows = sheets_exporter.fetch_all_records()
            except Exception:
                logger.exception("讀取 Google Sheets 失敗")
                return None, "讀取保單試算表時發生錯誤，請稍後再試。"
            summary = summarize_user_policies(all_rows, target_user_id=user_id)
            logger.info("健診 Sheets 讀取耗時 %.2fs rows=%s",
                        time.perf_counter() - t0, len(all_rows))
            for row in all_rows:
                if str(row.get("LINE User ID", "")).strip() == user_id and \
                        str(row.get("LINE 顯示名稱", "") or "").strip():
                    summary.display_name = str(row["LINE 顯示名稱"]).strip()
                    break
    try:
        summary.benefit_summary = flywheel_db.get_benefit_summary(user_id)
    except Exception:
        logger.exception("讀取保障彙總失敗，健診改用保額加總口徑")
    if not getattr(summary, "display_name", ""):
        summary.display_name = _cached_display_name(user_id)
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
    return checkup_guide.short_answer("gap", summary)



def _save_detail(user_key: str, kind: str, title: str,
                 reason: str = "", detail: str = "") -> None:
    """存第二/三層內容，點「看為什麼/看詳細說明」才展開。"""
    plain_reply.details.save(user_key, kind, title, reason, detail)


def _save_checkup_detail(user_key: str, summary, code: str = "gap",
                         db_policies=None) -> None:
    try:
        _save_detail(user_key, "checkup", "保單健診",
                     reason=checkup_guide.reason_answer(code, summary, db_policies),
                     detail=checkup_guide.detail_answer(code, summary, db_policies))
    except Exception:
        logger.exception("存健診詳細說明失敗（不擋回覆）")


def _send_detail(api: MessagingApi, event, user_key: str,
                 kind: str, layer: str) -> None:
    hit = plain_reply.details.get(user_key, kind)
    if not hit:
        _send(api, event, attach_quick_reply([TextMessage(text=(
            "這份詳細說明已過期（30 分鐘），請重新跑一次功能，"
            "我再幫你整理。"))]))
        return
    title, reason, detail = hit
    text = reason if layer == "reason" and reason else detail or reason
    if not text:
        text = detail or reason or "目前沒有更多詳細內容。"
    _send(api, event, attach_quick_reply(
        [TextMessage(text=to_line_text(text))]))


def _handle_benefit_summary_text(api, event, user_key: str, user_text: str) -> None:
    """「保障彙總」查看；「保障彙總建檔」+多行「項目 金額」建檔（實際給付口徑）。"""
    owner = personal_query.owner_label(_display_name(api, event, user_key))
    if user_text == "保障彙總":
        bs = flywheel_db.get_benefit_summary(user_key)
        text = ((f"這是{owner}的保障彙總\n"
                 + benefit_summary_mod.format_benefit_summary_text(bs)) if bs else
                "尚未建檔保障彙總。直接傳「保障彙總」截圖即可自動建檔（請遮住姓名、身分證字號、保單號碼），或輸入「保障彙總建檔」後換行逐項輸入，例如：\n"
                "一般身故 500萬\n意外身故 800萬\n醫療實支雜費限額 20萬\n"
                "疾病住院日額 3000~5000/天\n建檔後健診改依實際給付判斷，不再用保額加總。")
        _send(api, event, attach_quick_reply([TextMessage(text=text)]))
        return
    body = user_text[len("保障彙總建檔"):].strip()
    bs = benefit_summary_mod.parse_benefit_summary_text(body, user_key)
    if not bs:
        _send(api, event, attach_quick_reply([TextMessage(text=(
            "沒讀到可建檔的項目。請用「保障彙總建檔」換行後逐項輸入，"
            "例如「一般身故 500萬」。"))]))
        return
    if not flywheel_db.save_benefit_summary(user_key, bs):
        _send(api, event, attach_quick_reply([TextMessage(text=(
            "目前資料庫未啟用，保障彙總無法儲存，請稍後再試。"))]))
        return
    with _checkup_cache_lock:
        _checkup_cache.pop(user_key, None)
    _send(api, event, attach_quick_reply([TextMessage(text=(
        f"✅ 已建檔{owner}的保障彙總 {len(bs.items)} 項，健診改依實際給付判斷。\n"
        + benefit_summary_mod.format_benefit_summary_text(bs)))]))


def _run_checkup(api: MessagingApi, event, user_id: str) -> None:
    """圖表卡+問題卡合成一包 reply，送完等好友點選，不背景連發。"""
    if not _require_identified(api, event, "保單健診"):
        return
    _start_loading(api, event)
    t0 = time.perf_counter()
    summary, error = _load_checkup_summary(user_id)
    if error:
        _send(api, event, [TextMessage(text=error)])
        return
    # 圖表卡/回覆標明是哪位好友的健診（顯示名稱取不到用「您」）
    display_name = _display_name(api, event, user_id) or \
        getattr(summary, "display_name", "")
    try:
        summary.display_name = display_name
    except Exception:
        pass
    if summary.matched_rows == 0 and not summary.benefit_summary:
        owner = personal_query.owner_label(display_name)
        _send(api, event, [TextMessage(text=(
            f"目前在系統中還找不到{owner}的保單建檔紀錄喔！📋\n\n"
            "您可以先傳送清晰的「保單首頁」或「保障明細表」照片給我，"
            "我會自動幫您整理險種、保額並建檔，之後隨時輸入「保單健診」就能查看分析。"))])
        return
    try:
        summary_message = build_checkup_chart_card(summary)
    except Exception:
        logger.exception("健診圖表卡片建立失敗，改用純文字摘要")
        summary_message = TextMessage(text=to_line_text(format_user_summary_text(summary)))
    checkup_guide.sessions.reset(user_id)
    _save_checkup_detail(user_id, summary)
    # 同輪兩則：圖表卡＋問題卡各自自然高度（不合成等高 carousel 留空白），送出後等好友點選；
    # 建議/詳細說明存 detail，好友點「看為什麼/看詳細說明」才展開，
    # 不再背景 push 第二包。
    _send(api, event, attach_quick_reply([
        summary_message,
        checkup_guide.build_question_card(include_detail=True),
    ]))
    logger.info("健診一包送出總耗時 %.2fs", time.perf_counter() - t0)


def _build_checkup_messages(user_id: str, display_name: str = "") -> List:
    """相容舊呼叫：同步組裝（圖表、AI 建議、問題卡）。"""
    summary, error = _load_checkup_summary(user_id)
    if error:
        return [TextMessage(text=error)]
    if display_name:
        summary.display_name = display_name
    if summary.matched_rows == 0:
        return [TextMessage(text="目前在系統中還找不到您的保單建檔紀錄喔！📋")]
    try:
        summary_message = build_checkup_chart_card(summary)
    except Exception:
        summary_message = TextMessage(text=to_line_text(format_user_summary_text(summary)))
    checkup_guide.sessions.reset(user_id)
    _save_checkup_detail(user_id, summary)
    return coalesce_messages([summary_message,
            TextMessage(text=to_line_text(plain_reply.short_text(
                checkup_guide.short_answer("gap", summary), max_lines=6))),
            checkup_guide.build_question_card(include_detail=True)])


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
    _save_checkup_detail(user_key, summary, code, db_policies)
    asked = checkup_guide.sessions.mark_asked(user_key, code)
    _send(api, event, [
        TextMessage(text=to_line_text(answer)),
        checkup_guide.build_question_card(asked, include_detail=True),
    ])


# ---------------------------------------------------------------- 隱私/刪除/版本/額度
def _delete_my_data(user_key: str) -> dict:
    """刪除用戶全部資料：Sheets 列、DB 列、快取/session/記憶。回傳各類筆數。"""
    result = {"sheet_policy_rows": 0, "sheet_contact_rows": 0}
    if sheets_exporter:
        try:
            deleted = sheets_exporter.delete_user_rows(user_key)
            result["sheet_policy_rows"] = deleted.get("policy_rows", 0)
            result["sheet_contact_rows"] = deleted.get("contact_rows", 0)
        except Exception:
            logger.exception("刪除 Sheets 用戶列失敗")
            result["sheets_error"] = True
    try:
        result.update(flywheel_db.delete_user_data(user_key))
    except Exception:
        logger.exception("刪除 DB 用戶資料失敗")
        result["db_error"] = True
    _clear_user_state(user_key)
    _invalidate_checkup_cache(user_key)
    registry.clear_user(user_key)
    with _consent_lock:
        _consent_memory.discard(user_key)
    return result


def _is_private_chat(event) -> bool:
    """一對一聊天室（source.type == user）。群組/多人聊天室不處理個人資料。"""
    src = getattr(event, "source", None)
    return getattr(src, "type", None) == "user" and \
        bool(getattr(src, "user_id", None))


def _require_private(api: MessagingApi, event, feature: str) -> bool:
    if _is_private_chat(event):
        return True
    _send(api, event, attach_quick_reply([TextMessage(text=(
        f"「{feature}」只在一對一聊天室使用，請私訊 Carol，"
        "避免群組其他人看到你的資料 🙏"))]))
    return False


def _clear_checkup_temp(user_key: str) -> Dict[str, str]:
    """清除本人本次健診暫存（不動已建檔保單、工單）。"""
    steps: Dict[str, str] = {}
    quick_checkup.store.clear(user_key)
    steps["quick_checkup"] = "done"
    checkup_guide.sessions.clear(user_key)
    steps["checkup_session"] = "done"
    plain_reply.details.clear_kind(user_key, "checkup")
    steps["checkup_details"] = "done"
    _invalidate_checkup_cache(user_key)
    steps["checkup_cache"] = "done"
    return steps


def _execute_deletion(scope: str, user_key: str) -> Dict[str, str]:
    """privacy_deletion 的逐項執行器；冪等（資料不存在也視為完成）。"""
    if scope == "checkup_reports":
        steps = _clear_checkup_temp(user_key)
        steps["persisted_reports"] = "not_stored"  # 健診報告本來就不持久保存
        return steps
    if scope == "all_saved_personal_data":
        quick_checkup.store.clear(user_key)
        result = _delete_my_data(user_key)
        return {
            "sheets": ("failed" if result.get("sheets_error") else
                       "done" if sheets_exporter else "not_applicable"),
            "database": ("failed" if result.get("db_error") else
                         "done" if flywheel_db.enabled else "not_applicable"),
            "conversation_state": "done",
            "quick_checkup": "done",
        }
    raise ValueError("unknown scope")


def _deletion_revision(scope: str, user_key: str) -> str:
    """資料版本：確認前後不同就不執行，請本人重新確認影響範圍。"""
    if scope != "all_saved_personal_data":
        return "0"
    rows = _load_user_policy_rows(user_key)
    is_agent = bool(flywheel_db.get_agent(user_key)) if flywheel_db.enabled else False
    return f"rows={len(rows)};agent={int(is_agent)}"


_memory_deletion_store = privacy_deletion.MemoryDeletionStore()


def _deletion_store():
    if flywheel_db.enabled:
        return privacy_deletion.SqlDeletionStore(flywheel_db)
    return _memory_deletion_store


deletion_service = privacy_deletion.PrivacyDeletionService(
    store_provider=lambda: _deletion_store(),
    executor=lambda scope, user_key: _execute_deletion(scope, user_key),
    revision_fn=lambda scope, user_key: _deletion_revision(scope, user_key),
)


def _handle_privacy_action(api: MessagingApi, event, user_key: str,
                           action: str, params: Dict[str, str]) -> None:
    """個資管理與自主刪除（規格 7.7）。僅一對一私訊、僅本人資料。"""
    if not _require_private(api, event, "個資管理"):
        return
    if action == "privacy_manage":
        _send(api, event, [privacy.build_privacy_manage_card()])
        return
    if action == "privacy_clear_temp":
        _clear_checkup_temp(user_key)
        _send(api, event, attach_quick_reply([TextMessage(text=(
            "已清除本次健診資料（快速健診答案、健診暫存與快取）。\n"
            "已建檔的保單和顧問留言都沒有變動。"))]))
        return
    if action == "privacy_delete_review":
        scope = params.get("scope", "")
        try:
            token, _job = deletion_service.review(user_key, scope)
        except Exception:
            logger.exception("建立刪除確認失敗")
            _send(api, event, [TextMessage(text=(
                "現在沒辦法建立刪除確認，資料沒有被刪除。請稍後再試，"
                "或輸入「找顧問」請專人協助。"))])
            return
        is_agent = False
        if scope == "all_saved_personal_data" and flywheel_db.enabled:
            try:
                is_agent = bool(flywheel_db.get_agent(user_key))
            except Exception:
                logger.exception("查詢顧問身分失敗")
        _send(api, event, [privacy.build_deletion_review_card(
            token, scope, is_agent=is_agent,
            ttl_minutes=int(deletion_service.ttl.total_seconds() // 60))])
        return
    if action == "privacy_delete_confirm":
        _start_loading(api, event)
        outcome, job = deletion_service.confirm(user_key, params.get("cid", ""))
        if outcome in ("not_found", "expired"):
            text = ("這張確認卡已失效（超過有效時間或不是你的確認卡），資料沒有被刪除。"
                    "如果還要刪除，請到「個資管理」重新選擇。")
        elif outcome == "revision_changed":
            text = ("確認後你的資料有變動，為了避免刪錯範圍，這次沒有執行刪除。"
                    "請到「個資管理」重新確認影響範圍。")
        elif outcome == "already":
            text = ("這張確認卡已經用過了，不會重複刪除。\n\n"
                    + privacy.deletion_result_text(job)
                    if job and job.status not in (privacy_deletion.PENDING,
                                                  privacy_deletion.CANCELLED)
                    else "這張確認卡已經用過或已取消，不會重複刪除。")
        else:
            text = privacy.deletion_result_text(job)
        _send(api, event, attach_quick_reply([TextMessage(text=text)]))
        return
    if action == "privacy_delete_cancel":
        job = deletion_service.cancel(user_key, params.get("cid", ""))
        if job is not None and job.status not in (privacy_deletion.CANCELLED,
                                                  privacy_deletion.PENDING):
            text = ("這次刪除已經執行，取消只能用在還沒確認的刪除。\n\n"
                    + privacy.deletion_result_text(job))
        else:
            text = "好的，已取消，這次沒有刪除任何資料。"
        _send(api, event, attach_quick_reply([TextMessage(text=text)]))
        return
    if action == "privacy_delete_status":
        job = deletion_service.latest(user_key)
        text = privacy.deletion_result_text(job) if job else "目前沒有你的刪除紀錄。"
        _send(api, event, attach_quick_reply([TextMessage(text=text)]))
        return


def _handle_quick_checkup(api: MessagingApi, event, user_key: str,
                          action: str, params: Dict[str, str]) -> None:
    """快速健診（免填個資、不需同意/綁定、不持久保存；規格 7.3）。"""
    if not _require_private(api, event, "快速健診"):
        return
    if action == "checkup_quick":
        session = quick_checkup.store.start(user_key)
        _send(api, event, [quick_checkup.build_question_card(session)])
        return
    session, err = quick_checkup.store.answer(
        user_key, params.get("f", ""), params.get("v", ""),
        int(params.get("rev", "-1")))
    if err == "expired":
        _send(api, event, [TextMessage(text=(
            "這次快速健診已經逾時，答案已清除。想再做一次請點下面的按鈕。")),
            quick_checkup.build_entry_card()])
        return
    if err:
        current = quick_checkup.store.get(user_key)
        msgs = [TextMessage(text="這個按鈕是舊的，請從最新一題繼續 🙏")]
        if current and quick_checkup.next_field(current.answers):
            msgs.append(quick_checkup.build_question_card(current))
        _send(api, event, msgs)
        return
    if quick_checkup.next_field(session.answers) is not None:
        _send(api, event, [quick_checkup.build_question_card(session)])
        return
    quick_checkup.store.clear(user_key)  # 結果產生後立即清除暫存
    _send(api, event, [quick_checkup.build_result_card(session.answers)])


def _terms_version_text() -> str:
    """三商品條款版本日期（讀 data/terms_versions.json，crawler 每月更新）。"""
    import json
    versions = {}
    try:
        path = config.resolve_path("data/terms_versions.json")
        if path.exists():
            versions = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("讀取條款版本檔失敗")
    lines = ["📄 目前條款版本（官方來源抓取日期）："]
    for policy_id, policy in registry.policies.items():
        info = versions.get(policy_id) or {}
        fetched = str(info.get("fetched_at") or "")[:10]
        pages = info.get("pages")
        label = f"【{policy['insurer']} - {policy['name']}】"
        if fetched:
            lines.append(f"• {label}：{fetched} 更新"
                         + (f"（{pages} 頁）" if pages else ""))
        else:
            lines.append(f"• {label}：版本日期未記錄（官方來源暫無法自動抓取，"
                         "沿用既有條款檔，實際條款以保險公司公告為準）")
    lines.append("\n條款每月自動檢查官方來源更新；查詢時回答會標示查詢依據商品。")
    return "\n".join(lines)


def _quota_text() -> str:
    usage = flywheel_db.push_usage()
    limit = config.PUSH_MONTHLY_LIMIT
    if usage["total"] is None:
        return "資料庫尚未啟用，推播額度無法統計。"
    remaining = max(limit - usage["total"], 0)
    low_stopped = usage["total"] >= limit * 0.8
    return (
        f"📨 推播額度（{usage['month']}）\n"
        f"• 已用：{usage['total']} / {limit} 則（高優先 {usage['high']}、低優先 {usage['low']}）\n"
        f"• 剩餘：{remaining} 則\n"
        + ("• 低優先推播（行銷喚醒/旅平卡位）已暫停，保留額度給繳費提醒與顧問警報。"
           if low_stopped else "• 低優先推播正常運作中（用量達 80% 後自動暫停）。")
    )


# ---------------------------------------------------------------- 事件處理
def handle_follow(api: MessagingApi, event: FollowEvent) -> None:
    user_key = _user_key(event)
    messages = [TextMessage(
        text="您好！歡迎使用智慧保險助理，我可以幫您查詢保單條款、整理保單照片，並進行保單結構健診。")]
    if not _has_consent(user_key):
        messages.append(privacy.build_privacy_card(consented=False))
    messages.append(build_insurance_main_menu())
    messages.append(_web_menu_link_message())
    _send(api, event, attach_quick_reply(messages))


def _record_contact(user_id: str, content: str) -> None:
    if sheets_exporter:
        try:
            sheets_exporter.append_contact_request(
                user_id, content,
                display_name=_cached_display_name(user_id))
            return
        except Exception:
            logger.exception("寫入諮詢需求失敗")
    logger.info("專人諮詢需求 user=%s content=%s", user_id, deidentify.mask_text(content))


def _answer_question(api: MessagingApi, event: MessageEvent, user_key: str, question: str,
                     prefix_text: str = "") -> None:
    # 防呆：泛問試算/理賠多少且未指明商品時，依保戶額度回答，不引用
    # 先前鎖定商品（如美元壽險）的條款段落充數。
    if preclaim_calc.is_amount_question(question) \
            and not _explicit_product_mentioned(question):
        session = preclaim.sessions.get(user_key) or {}
        _send_preclaim_calc(api, event, user_key,
                            session.get("scenario") or _infer_scenario(question),
                            session.get("detail") or question)
        return
    _start_loading(api, event)

    policy, auto_switched = registry.route_question(user_key, question)
    if not policy:
        _send(
            api,
            event,
            [
                TextMessage(text=(prefix_text + "\n" if prefix_text else "") +
                            "請問您想查詢哪一張保單的條款呢？請先點選下方商品，或在問題中註明保險公司與商品名稱："),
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
    if prefix_text:
        header = f"{prefix_text}\n{header}"
    _send(api, event, attach_quick_reply([TextMessage(text=to_line_text(f"{header}\n\n{answer}"))]))


def _preclaim_policy_summary(user_key: str) -> str:
    """保單摘要文字（預審/R02 用）：與健診同路徑，DB 優先、Sheets 備援。"""
    try:
        summary, error = _load_checkup_summary(user_key)
        if error or not summary or not summary.matched_rows:
            return ""
        return format_user_summary_text(summary)
    except Exception:
        logger.exception("理賠預審讀取保單摘要失敗")
        return ""


def _load_user_policy_rows(user_key: str) -> List[dict]:
    """保戶建檔列（Sheets 格式）：DB policies 優先、Sheets 備援，與健診同口徑。"""
    if flywheel_db.enabled:
        try:
            db_rows = rows_from_db_policies(flywheel_db.user_policies(user_key), user_key)
            if db_rows:
                return db_rows
        except Exception:
            logger.exception("理賠預審讀取 DB 保單失敗，改讀 Sheets")
    if sheets_exporter:
        try:
            return [r for r in sheets_exporter.fetch_all_records()
                    if str(r.get("LINE User ID", "")).strip() == user_key]
        except Exception:
            logger.exception("理賠預審讀取 Sheets 失敗")
    return []


def _preclaim_calc(user_key: str, scenario: str, detail: str) -> preclaim_calc.PreclaimCalc:
    return preclaim_calc.calculate(_load_user_policy_rows(user_key), scenario, detail)


def _start_claim_assist(api: MessagingApi, event, user_key: str) -> None:
    """理賠協助合併入口：預審試算＋懶人包文件清單同一流程。"""
    claim_pack.sessions.clear(user_key)
    preclaim.sessions.start(user_key)
    _send(api, event, [TextMessage(text=preclaim.INTRO),
                       preclaim.build_scenario_card()])


def _claim_assist_pack(user_key: str, detail: str):
    return claim_pack.build_pack(
        _load_user_policy_rows(user_key), deidentify.mask_text(detail))


def _save_claim_assist_detail(user_key: str, calc, pack) -> None:
    detail = (preclaim_calc.detail_calc_text(calc) + "\n\n"
              + claim_pack.detail_pack_text(pack) + "\n\n" + preclaim.DISCLAIMER)
    for kind in ("claim_assist", "preclaim", "claim_pack"):
        _save_detail(user_key, kind, "理賠協助",
                     reason=preclaim_calc.reason_calc_text(calc), detail=detail)


def _send_preclaim_calc(api: MessagingApi, event: MessageEvent, user_key: str,
                        scenario: str, detail: str,
                        extra_text: str = "") -> preclaim_calc.PreclaimCalc:
    """依實際額度試算＋文件清單一包送出（追問提示併入同一包，不連發）。"""
    calc = _preclaim_calc(user_key, scenario, detail)
    pack = _claim_assist_pack(user_key, detail)
    _save_claim_assist_detail(user_key, calc, pack)
    messages = [
        TextMessage(text=to_line_text(preclaim_calc.short_calc_text(calc))),
        claim_pack.build_pack_card(pack),
        TextMessage(text=to_line_text(claim_pack.short_pack_text(pack))),
    ]
    if extra_text:
        messages.append(TextMessage(text=extra_text))
    _send(api, event, attach_quick_reply(messages))
    return calc


def _explicit_product_mentioned(question: str) -> bool:
    """問題有明確指明公司/商品（可走條款問答）；泛問試算則否。"""
    q = question.lower()
    for p in registry.policies.values():
        insurer_short = p.get("insurer", "").replace("人壽", "")
        if insurer_short and insurer_short.lower() in q:
            # 只提公司但同公司多商品時仍需商品/類別線索，否則視為未指明
            if p["name"].lower() in q or any(
                    kw and kw not in registry._GENERIC_TERMS and kw.lower() in q
                    for kw in p.get("keywords", [])):
                return True
        elif p["name"].lower() in q:
            return True
    return False


def _finish_claim_assist(api: MessagingApi, event, user_key: str,
                         scenario: str, detail: str) -> bool:
    """試算（實際額度）→ 文件清單/關鍵字 → 找顧問（卡片按鈕）。"""
    _start_loading(api, event)
    calc = _preclaim_calc(user_key, scenario, detail)
    est = preclaim.estimate_with_ai(
        scenario, detail, _preclaim_policy_summary(user_key),
        coverage_text=preclaim_calc.coverage_prompt_text(calc),
        rule_estimate=calc.estimate_text,
        rule_points=(calc.lines + preclaim_calc.NOTES)[:4] if calc.items else None)
    pack = _claim_assist_pack(user_key, detail)
    preclaim.sessions.update(user_key, state="estimated", detail=detail)
    _record_contact(user_key, f"理賠協助：{scenario}／{detail}")
    _run_flywheel_actions(flywheel_db.log_event(
        user_key, "preclaim_queried",
        payload={"scenario": scenario, "detail": detail}), from_event=True)
    _save_claim_assist_detail(user_key, calc, pack)
    _send(api, event, attach_quick_reply([
        preclaim.build_estimate_card(scenario, detail, est),
        TextMessage(text=to_line_text(preclaim_calc.short_calc_text(calc))),
        claim_pack.build_pack_card(pack),
        TextMessage(text=to_line_text(claim_pack.short_pack_text(pack))),
    ]))
    return True


def _handle_preclaim_text(api: MessagingApi, event: MessageEvent, user_key: str, user_text: str) -> bool:
    """回傳 True 表示已由理賠預審流程處理。"""
    session = preclaim.sessions.get(user_key)
    if session and (user_text.lower() in MENU_COMMANDS
                    or user_text in CHECKUP_COMMANDS | CONTACT_COMMANDS
                    | CLEAR_COMMANDS | PRIVACY_COMMANDS | DISCLAIMER_COMMANDS
                    | TERMS_COMMANDS | SELECT_COMMANDS
                    or insurance_education.is_trigger(user_text)
                    or policy_planning.is_trigger(user_text)
                    or premium_checkup.is_trigger(user_text)
                    or family_policies.is_trigger(user_text)
                    or product_catalog.parse_product_command(user_text)):
        preclaim.sessions.clear(user_key)
        return False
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
        _start_claim_assist(api, event, user_key)
        return True
    if not session:
        # 流程外泛問試算/理賠多少且未指明商品：依保戶額度回答並引導預審，
        # 不得落入條款問答隨機引用單一商品段落（截圖回報的錯誤）。
        if preclaim_calc.is_amount_question(user_text) \
                and not _explicit_product_mentioned(user_text):
            scenario = _infer_scenario(user_text)
            detail = user_text
            preclaim.sessions.start(user_key)
            preclaim.sessions.update(user_key, state="estimated",
                                     scenario=scenario, detail=detail)
            _send_preclaim_calc(api, event, user_key, scenario, detail)
            return True
        return False
    if session["state"] == "awaiting_scenario":
        if preclaim_calc.is_amount_question(user_text) \
                and not user_text.startswith("情境："):
            _send(api, event, [TextMessage(text=(
                "試算會依你實際的保單額度計算。請先點選就醫情境，"
                "我再依該情境對應的實支限額/日額/定額幫你算。")),
                preclaim.build_scenario_card()])
            return True
        if not user_text.startswith("情境：") and user_text not in preclaim.SCENARIOS:
            # 直接輸入診斷字眼：跳過選情境，直接試算＋文件清單
            scenario = _infer_scenario(user_text)
            preclaim.sessions.update(user_key, state="awaiting_detail",
                                     scenario=scenario)
            return _finish_claim_assist(api, event, user_key, scenario, user_text)
        scenario = user_text.removeprefix("情境：").strip()
        preclaim.sessions.update(user_key, state="awaiting_detail", scenario=scenario)
        _send(api, event, [TextMessage(text=(
            f"收到，情境是「{scenario}」。\n"
            "請簡述您的預計治療項目、住院天數與預估自費金額"
            "（例如：預計做腹腔鏡膽囊切除，住 2 天，自費約 6 萬）。"))])
        return True
    if session["state"] == "awaiting_detail":
        # 還沒給治療細節就追問額度：先依現有保額列上限，再請補自費/天數
        if preclaim_calc.is_amount_question(user_text) \
                and preclaim_calc.extract_self_pay(user_text) is None \
                and preclaim_calc.extract_hospital_days(user_text) is None:
            _send_preclaim_calc(
                api, event, user_key, session.get("scenario", ""), user_text,
                extra_text=("再告訴我預計治療項目、住院天數與預估自費金額，"
                            "我就能算出估可申請金額與自付缺口。"))
            return True
        return _finish_claim_assist(api, event, user_key,
                                    session.get("scenario", ""), user_text)
    if session["state"] == "estimated":
        # 預審完成後追問試算額度：留在預審流程依保戶額度回答（截圖情境），
        # 不得掉出流程去引用先前鎖定商品的條款段落。
        if preclaim_calc.is_amount_question(user_text) \
                and not _explicit_product_mentioned(user_text):
            detail = session.get("detail", "")
            # 追問帶新自費/天數時併入細節重算
            if preclaim_calc.extract_self_pay(user_text) is not None \
                    or preclaim_calc.extract_hospital_days(user_text) is not None:
                detail = f"{detail} {user_text}".strip()
                preclaim.sessions.update(user_key, detail=detail)
            _send_preclaim_calc(api, event, user_key,
                                session.get("scenario", ""), detail)
            return True
    return False


# ---------------------------------------------------------------- 個人保障直答/意圖確認
# Lin 2026-12-17：不在主選單的問題不要亂回答，要針對問題解決。
# 個人保障關鍵字（住院日額等）用該好友建檔資料直答；明確條款問題才進
# 條款問答/商品選擇；無法判斷先確認意圖（查我的保障/查商品條款/找顧問）。
CLARIFY_TTL_SECONDS = 10 * 60
_pending_clarify: Dict[str, tuple] = {}
_pending_clarify_lock = threading.Lock()
# 防連續彈卡冷卻：剛彈過意圖卡、好友沒點又傳訊息，不重彈同卡
_last_clarify_card_at: Dict[str, float] = {}
# 上一輪商品卡片狀態（PRODUCT_MENU + 類別），5 分鐘有效，供追問快篩
PRODUCT_CONTEXT_TTL_SECONDS = 5 * 60
_last_product_context: Dict[str, tuple] = {}
_last_product_context_lock = threading.Lock()


def _set_product_context(user_key: str, category: str = "") -> None:
    with _last_product_context_lock:
        _last_product_context[user_key] = (
            intent_gate.PRODUCT_MENU, category or "",
            time.time() + PRODUCT_CONTEXT_TTL_SECONDS)


def _get_product_context(user_key: str) -> tuple:
    """回 (last_intent, category)；過期回 (None, "") 並清除。"""
    with _last_product_context_lock:
        hit = _last_product_context.get(user_key)
        if not hit or hit[2] <= time.time():
            _last_product_context.pop(user_key, None)
            return None, ""
        return hit[0], hit[1]


def _llm_classify_intent(text: str, last_intent: str = "NONE"):
    """模糊保險訊息才呼叫 Gemini 分類；逾時/未設定回 None 退回規則。"""
    if not config.gemini_configured():
        return None
    from app.insurance_ai import classify_intent_llm
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(
            classify_intent_llm, text, last_intent,
            product_catalog.catalog_summary_text()).result(timeout=4)

_TERMS_VOCAB_RE = re.compile(
    r"(等待期|等待期間|給付|賠付|上限|除外|不賠|解約|宣告利率|增值|續保|"
    r"繳費年期|保障範圍|條款定義|申請文件|理賠文件|生效日|到期)")


def _set_pending_clarify(user_key: str, text: str) -> None:
    with _pending_clarify_lock:
        _pending_clarify[user_key] = (text, time.time() + CLARIFY_TTL_SECONDS,
                                      False)


def _mark_pending_terms(user_key: str) -> None:
    """使用者在意圖確認點了「查商品條款」：選好商品後自動回答原問題。
    未點過就直接選商品（一般條款查詢）不自動回答，避免誤觸舊問題。"""
    with _pending_clarify_lock:
        hit = _pending_clarify.get(user_key)
        if hit and hit[1] > time.time():
            _pending_clarify[user_key] = (hit[0], hit[1], True)


def _pop_pending_clarify(user_key: str, terms_only: bool = False) -> str:
    with _pending_clarify_lock:
        hit = _pending_clarify.get(user_key)
        if not hit or hit[1] <= time.time():
            _pending_clarify.pop(user_key, None)
            return ""
        if terms_only and not hit[2]:
            return ""
        _pending_clarify.pop(user_key, None)
        return hit[0]


def _peek_pending_clarify(user_key: str) -> str:
    with _pending_clarify_lock:
        hit = _pending_clarify.get(user_key)
    return hit[0] if hit and hit[1] > time.time() else ""


def _mentions_insurer_or_product(question: str) -> bool:
    q = question.lower()
    for p in registry.policies.values():
        insurer = p.get("insurer", "")
        insurer_short = insurer.replace("人壽", "")
        if (insurer and insurer.lower() in q) or \
                (insurer_short and insurer_short.lower() in q) or \
                p["name"].lower() in q:
            return True
    return _explicit_product_mentioned(question)


def _is_explicit_terms_question(user_key: str, question: str) -> bool:
    """明確條款問題：提到條款/商品名/保險公司，或已鎖定商品且問條款用語。"""
    if "條款" in question or _mentions_insurer_or_product(question):
        return True
    return bool(registry.get_user_policy(user_key)
                and _TERMS_VOCAB_RE.search(question))


def _handle_personal_query(api: MessagingApi, event, user_key: str,
                           query) -> None:
    """用該好友自己的建檔資料回答個人保障金額（userId 隔離）。"""
    if not _require_identified(api, event, "查我的保障"):
        return
    if not _require_consent(api, event, user_key, "查我的保障"):
        return
    _start_loading(api, event)
    summary, _error = _load_checkup_summary(user_key)
    bs = getattr(summary, "benefit_summary", None) if summary else None
    if not bs:
        try:
            bs = flywheel_db.get_benefit_summary(user_key)
        except Exception:
            logger.exception("讀取保障彙總失敗（個人保障直答）")
    display_name = _display_name(api, event, user_key) or \
        getattr(summary, "display_name", "") or ""
    answer = personal_query.build_personal_answer(
        query, display_name=display_name, benefit_summary=bs,
        summary=summary)
    if not answer.found:
        # 保障彙總查不到該項 → 再看保單明細（保額口徑，回答會標示）
        rows = _load_user_policy_rows(user_key)
        if rows:
            answer = personal_query.build_personal_answer(
                query, display_name=display_name, benefit_summary=bs,
                policy_rows=rows, summary=summary)
    _save_detail(user_key, "personal", query.title,
                 reason=answer.short_text, detail=answer.detail_text)
    _send(api, event, attach_quick_reply([
        answer.card,
        TextMessage(text=to_line_text(plain_reply.short_text(
            answer.short_text, max_lines=6))),
    ]))


def _handle_free_text_intent(api: MessagingApi, event, user_key: str,
                             user_text: str) -> bool:
    """自由文字意圖路由。回 True=已處理；False=交給理賠/條款流程。

    順序：個人保障關鍵字直答 > 明確條款問題（放行）> 理賠試算（放行）
    > 無法判斷先確認意圖，不跳條款商品選單、不亂猜。
    """
    if preclaim.is_trigger(user_text):
        return False
    last_intent, last_category = _get_product_context(user_key)
    product_result = intent_gate.classify_product_followup(
        user_text, last_intent, last_category)
    if product_result:
        _set_product_context(user_key, last_category)
        if product_result.intent == intent_gate.PRODUCT_UNAVAILABLE:
            card = product_catalog.build_product_more_card(
                unavailable=product_result.detail)
        else:
            guides = ([c for c in product_result.detail[6:].split(",") if c]
                      if product_result.detail.startswith("guide:") else [])
            card = product_catalog.build_product_more_card(
                category=last_category or None,
                guide_categories=guides or None)
        _send(api, event, attach_quick_reply([card]))
        return True
    # 方案4-B 使用者自行輸入保費（不儲存）
    _up = compare_handler.user_premium_text(user_key, user_text)
    if _up:
        _send(api, event, attach_quick_reply(_up))
        return True
    # 保費試算比較（官方費率表）：「30歲 男 比較住院日額」
    quote_req = premium_rates.parse_quote_request(user_text)
    if quote_req is not None:
        if quote_req.get("need") == "age":
            _send(api, event, attach_quick_reply([TextMessage(text=(
                "輸入年紀試算保費：請告訴我年齡、性別與想比較的保障，"
                "例如「30歲 男 比較住院日額」或「45歲 女 比較癌症險保費」。"))]))
            return True
        if quote_req.get("need") == "gender":
            _send(api, event, attach_quick_reply([TextMessage(text=(
                f"好的，{quote_req.get('age')} 歲。請再告訴我性別"
                "（男/女），例如「30歲 男 比較住院日額」。"))]))
            return True
        _set_product_context(user_key, quote_req["category"])
        card = premium_rates.build_quote_card(
            quote_req["category"], quote_req["age"], quote_req["gender"],
            occupation_class=quote_req.get("occupation_class"),
            age_is_insurance_age=quote_req.get("age_is_insurance_age", True))
        _send(api, event, attach_quick_reply([card]))
        return True
    query = personal_query.classify_personal_query(user_text)
    explicit_terms = _is_explicit_terms_question(user_key, user_text)
    possessive = ("我的" in user_text or "我有" in user_text
                  or user_text == "查我的保障")
    if query and (not explicit_terms or
                  (possessive and not _mentions_insurer_or_product(user_text))):
        _pop_pending_clarify(user_key)
        _handle_personal_query(api, event, user_key, query)
        return True
    if explicit_terms:
        _pop_pending_clarify(user_key)
        return False
    if preclaim_calc.is_amount_question(user_text):
        return False  # 理賠試算交給理賠協助依實際額度回答
    # 六分類閘門：閒聊/超出範圍單則友善文字跳過選單；只有模糊保險跳卡。
    # 已鎖定商品時無關判定放寬（可能是條款追問），交給條款流程。
    result = intent_gate.classify_intent(
        user_text,
        lambda t: _llm_classify_intent(t, last_intent or "NONE"),
        last_intent=last_intent, last_category=last_category)
    if result.intent == intent_gate.CHITCHAT:
        _send(api, event, [TextMessage(
            text=result.reply or intent_gate.chitchat_reply(user_text))])
        return True
    if result.intent == intent_gate.OUT_OF_SCOPE:
        if registry.get_user_policy(user_key):
            return False
        _send(api, event, [TextMessage(
            text=result.reply or intent_gate.OUT_OF_SCOPE_TEXT)])
        return True
    if result.intent in (intent_gate.PRODUCT_MORE,
                         intent_gate.PRODUCT_UNAVAILABLE):
        _set_product_context(user_key, last_category)
        card = product_catalog.build_product_more_card(
            category=last_category or None,
            unavailable=(result.detail if result.intent
                         == intent_gate.PRODUCT_UNAVAILABLE else ""))
        _send(api, event, attach_quick_reply([card]))
        return True
    if result.intent == intent_gate.HUMAN_ADVISOR:
        _pop_pending_clarify(user_key)
        if _require_consent(api, event, user_key, "找顧問"):
            _prompt_contact_advisor(api, event)
        return True
    if result.intent == intent_gate.POLICY_COVERAGE:
        _handle_personal_query(api, event, user_key,
                               personal_query.OVERVIEW_QUERY)
        return True
    if result.intent == intent_gate.PRODUCT_TERMS:
        return False
    # UNCLEAR_INSURANCE：唯一跳三選一卡；冷卻期內不重彈同卡
    last_card = _last_clarify_card_at.get(user_key, 0)
    if time.time() - last_card < CLARIFY_TTL_SECONDS and \
            _peek_pending_clarify(user_key):
        _set_pending_clarify(user_key, user_text)
        _send(api, event, [TextMessage(text=intent_gate.COOLDOWN_TEXT)])
        return True
    _set_pending_clarify(user_key, user_text)
    _last_clarify_card_at[user_key] = time.time()
    _send(api, event, [personal_query.build_clarify_card(user_text)])
    return True


def _infer_scenario(text: str) -> str:
    if any(w in text for w in ("癌", "重大傷病")):
        return "其他疾病/意外"
    if any(w in text for w in ("意外", "骨折", "車禍")):
        return "其他疾病/意外"
    if "門診" in text:
        return "門診手術/處置"
    if any(w in text for w in ("自費醫材", "新式療法", "標靶", "免疫")):
        return "自費醫材/新式療法"
    return "住院＋手術"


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

    if user_text in INVITE_COMMANDS:
        info = flywheel_db.create_agent_invite(user_key)
        if not flywheel_db.enabled:
            _send(api, event, [TextMessage(text="資料庫尚未啟用，邀請碼功能暫時無法使用。")])
        elif not info:
            _send(api, event, [TextMessage(text="僅現有顧問可產生邀請碼。")])
        else:
            _send(api, event, [TextMessage(text=(
                f"🎫 一次性顧問邀請碼：{info['code']}\n"
                f"有效期限 {info['valid_days']} 天，用過即失效。\n"
                f"請新顧問傳送「顧問註冊 姓名 {info['code']}」完成註冊。"))])
        return True

    if user_text in QUOTA_COMMANDS:
        if not flywheel_db.get_agent(user_key):
            _send(api, event, [TextMessage(text="推播額度僅供顧問查詢。")])
        else:
            _send(api, event, [TextMessage(text=_quota_text())])
        return True

    if user_text == "顧問註冊" or user_text.startswith("顧問註冊 "):
        # 格式：顧問註冊 [姓名] [邀請碼]；INV-XXXX 或白名單共用碼視為邀請碼
        tokens = user_text.removeprefix("顧問註冊").split()
        invite_code = ""
        if tokens and (tokens[-1].upper().startswith("INV-")
                       or tokens[-1].upper() in
                       {w.upper() for w in flywheel_db.agent_whitelist()}):
            invite_code = tokens.pop()
        name = " ".join(tokens)
        info = flywheel_db.register_agent(user_key, name, invite_code=invite_code)
        if not info:
            _send(api, event, [TextMessage(text="資料庫尚未啟用，顧問註冊暫時無法使用。")])
        elif info.get("status") == "not_whitelisted":
            _send(api, event, [TextMessage(text=(
                "顧問註冊採邀請制，請向管理員或現有顧問索取邀請碼，"
                "再傳送「顧問註冊 姓名 邀請碼」完成註冊。"))])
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
        if not _require_consent(api, event, user_key, "推薦碼綁定"):
            return True
        result = flywheel_db.bind_referral(user_key, m.group(1))
        status = result.get("status")
        if status == "bound":
            _run_flywheel_actions(result.get("actions") or [], from_event=True)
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
    _pop_pending_clarify(user_key)
    with _profile_cache_lock:
        _profile_cache.pop(user_key, None)
    question_dedupe.clear()
    preclaim.sessions.clear(user_key)
    checkup_guide.sessions.clear(user_key)
    policy_planning.sessions.clear(user_key)
    premium_checkup.health_sessions.clear(user_key)
    family_policies.sessions.clear(user_key)
    claim_pack.sessions.clear(user_key)
    plain_reply.details.clear_user(user_key)
    with _last_product_context_lock:
        _last_product_context.pop(user_key, None)


def _start_planning(api: MessagingApi, event, user_key: str) -> None:
    policy_planning.sessions.start(user_key)
    _send(api, event, [TextMessage(text=policy_planning.INTRO),
                       policy_planning.build_step_card(policy_planning.STEP_ORDER[0])])


def _finish_planning(api: MessagingApi, event, user_key: str, answers: dict) -> None:
    """規劃完成：有建檔保單扣實際額度算缺口；session 立即清除（不保存問答）。"""
    filed = None
    try:
        summary, error = _load_checkup_summary(user_key)
        if not error and summary and summary.matched_rows:
            filed = {cat: data.get("numeric_sum", 0)
                     for cat, data in summary.coverage_by_category.items()}
    except Exception:
        logger.exception("規劃讀取建檔保單失敗，改用問答已有保障")
    plan = policy_planning.build_plan(answers, filed_coverage=filed)
    policy_planning.sessions.clear(user_key)
    _save_detail(user_key, "planning", "保單規劃",
                 reason=policy_planning.reason_explanation(plan),
                 detail=policy_planning.detail_explanation(plan))
    _send(api, event, attach_quick_reply([
        policy_planning.build_plan_card(plan),
        TextMessage(text=to_line_text(policy_planning.explain_with_ai(plan))),
    ]))


def _handle_planning_answer(api: MessagingApi, event, user_key: str,
                            step: str, raw_value: str) -> bool:
    session = policy_planning.sessions.get(user_key)
    if not session or session.get("step") != step:
        return False
    value = policy_planning.parse_answer(step, raw_value)
    if value is None:
        _send(api, event, [TextMessage(text="這個回答我看不懂，請點選按鈕或換個方式輸入 🙏"),
                           policy_planning.build_step_card(step)])
        return True
    answers = dict(session.get("answers") or {})
    answers[step] = value
    idx = policy_planning.STEP_ORDER.index(step)
    if idx + 1 >= len(policy_planning.STEP_ORDER):
        _finish_planning(api, event, user_key, answers)
    else:
        next_step = policy_planning.STEP_ORDER[idx + 1]
        policy_planning.sessions.update(user_key, step=next_step, answers=answers)
        _send(api, event, [policy_planning.build_step_card(next_step)])
    return True


def _handle_planning_text(api: MessagingApi, event: MessageEvent,
                          user_key: str, user_text: str) -> bool:
    if policy_planning.is_trigger(user_text):
        if not _require_consent(api, event, user_key, "保單規劃"):
            return True
        _start_planning(api, event, user_key)
        return True
    session = policy_planning.sessions.get(user_key)
    if session:
        if user_text in CANCEL_COMMANDS:
            policy_planning.sessions.clear(user_key)
            _send(api, event, attach_quick_reply(
                [TextMessage(text="好的，已取消保單規劃，回答未保存。")]))
            return True
        # 中途改用其他明確功能：結束規劃 session，不攔截該指令
        if preclaim.is_trigger(user_text) or user_text.startswith(
                ("同步保單", "顧問註冊", "我的推薦碼", "產生邀請碼")):
            policy_planning.sessions.clear(user_key)
            return False
        return _handle_planning_answer(api, event, user_key,
                                       session.get("step", ""), user_text)
    return False



def _run_premium_checkup(api: MessagingApi, event, user_key: str) -> None:
    report = premium_checkup.analyze(_load_user_policy_rows(user_key))
    _save_detail(user_key, "premium", "保費體檢",
                 reason=premium_checkup.reason_report_text(report),
                 detail=premium_checkup.detail_report_text(report))
    _send(api, event, attach_quick_reply([
        premium_checkup.build_report_card(report),
        TextMessage(text=to_line_text(premium_checkup.short_report_text(report))),
    ]))


def _handle_premium_text(api: MessagingApi, event: MessageEvent,
                         user_key: str, user_text: str) -> bool:
    if not premium_checkup.is_trigger(user_text):
        return False
    if _require_consent(api, event, user_key, "保費體檢"):
        _run_premium_checkup(api, event, user_key)
    return True


def _family_data(user_key: str):
    members = flywheel_db.household_members(user_key)
    policies = flywheel_db.user_policies(user_key)
    return members, policies


def _send_family_overview(api: MessagingApi, event, user_key: str,
                          prefix_text: str = "") -> None:
    if not flywheel_db.enabled:
        _send(api, event, attach_quick_reply([TextMessage(text=(
            "👨‍👩‍👧 家庭保單需要資料庫保存成員與歸戶資料，目前尚未啟用。\n"
            "先用「保單健診」看本人保障，家庭功能啟用後即可新增家人。"))]))
        return
    members, policies = _family_data(user_key)
    _save_detail(user_key, "family", "家庭保單",
                 detail=family_policies.detail_overview_text(members, policies))
    messages = ([TextMessage(text=prefix_text)] if prefix_text else []) + [
        family_policies.build_family_card(members, policies),
        TextMessage(text=to_line_text(
            family_policies.short_overview_text(members, policies))),
    ]
    _send(api, event, attach_quick_reply(messages))


def _handle_family_text(api: MessagingApi, event: MessageEvent,
                        user_key: str, user_text: str) -> bool:
    session = family_policies.sessions.get(user_key)
    if family_policies.is_trigger(user_text):
        if _require_consent(api, event, user_key, "家庭保單"):
            _send_family_overview(api, event, user_key)
        return True
    if family_policies.is_add_trigger(user_text):
        if not _require_consent(api, event, user_key, "家庭保單"):
            return True
        parsed = family_policies.parse_member_input(user_text)
        if parsed is None:
            family_policies.sessions.start(user_key, "awaiting_member")
            _send(api, event, [TextMessage(text=family_policies.ADD_PROMPT)])
            return True
        return _add_family_member(api, event, user_key, parsed)
    if session and session.get("state") == "awaiting_member":
        if user_text in CANCEL_COMMANDS:
            family_policies.sessions.clear(user_key)
            _send(api, event, attach_quick_reply(
                [TextMessage(text="好的，已取消新增家人。")]))
            return True
        parsed = family_policies.parse_member_input(user_text)
        if parsed is None:
            _send(api, event, [TextMessage(text=(
                "格式看不懂，請照範例輸入：\n" + family_policies.ADD_PROMPT))])
            return True
        return _add_family_member(api, event, user_key, parsed)
    if family_policies.is_assign_trigger(user_text):
        if _require_consent(api, event, user_key, "家庭保單"):
            _start_family_assign(api, event, user_key)
        return True
    return False


def _add_family_member(api: MessagingApi, event, user_key: str, parsed) -> bool:
    if not flywheel_db.enabled:
        _send(api, event, [TextMessage(text="家庭成員需要資料庫保存，目前尚未啟用。")])
        return True
    member = flywheel_db.add_household_member(
        user_key, parsed.relation, parsed.name, parsed.birth_date,
        is_primary_earner=parsed.is_primary_earner)
    family_policies.sessions.clear(user_key)
    if not member:
        _send(api, event, [TextMessage(text="新增家人失敗，請稍後再試。")])
        return True
    _send(api, event, attach_quick_reply([TextMessage(text=(
        f"✅ 已新增家人：{family_policies.member_label(member)}\n"
        "接著輸入「指定保單歸戶」，把保單指定被保險人與要保人，"
        "我會檢查豁免缺口；或輸入「家庭保單」看全家總覽。"))]))
    return True


def _start_family_assign(api: MessagingApi, event, user_key: str) -> None:
    if not flywheel_db.enabled:
        _send(api, event, [TextMessage(text="保單歸戶需要資料庫，目前尚未啟用。")])
        return
    policies = flywheel_db.user_policies(user_key)
    if not policies:
        _send(api, event, attach_quick_reply([TextMessage(text=(
            "目前沒有建檔保單可歸戶。請先傳保單照片建檔或輸入「同步保單」。"))]))
        return
    family_policies.sessions.start(user_key, "assign_policy", policies=policies)
    _send(api, event, [family_policies.build_assign_policy_card(policies)])


def _send_claim_pack(api: MessagingApi, event, user_key: str,
                     diagnosis_text: str) -> None:
    diagnosis_text = deidentify.mask_text(diagnosis_text)
    pack = claim_pack.build_pack(_load_user_policy_rows(user_key), diagnosis_text)
    claim_pack.sessions.clear(user_key)
    _record_contact(user_key, f"理賠懶人包：{diagnosis_text[:80]}")
    _save_claim_assist_detail(user_key, pack.calc, pack)
    _send(api, event, attach_quick_reply([
        TextMessage(text=to_line_text(preclaim_calc.short_calc_text(pack.calc))),
        claim_pack.build_pack_card(pack),
        TextMessage(text=to_line_text(claim_pack.short_pack_text(pack))),
    ]))


def _handle_claim_pack_text(api: MessagingApi, event: MessageEvent,
                            user_key: str, user_text: str) -> bool:
    if claim_pack.is_trigger(user_text):
        if _require_consent(api, event, user_key, "理賠協助"):
            _start_claim_assist(api, event, user_key)
        return True
    session = claim_pack.sessions.get(user_key)
    if session:
        if user_text in CANCEL_COMMANDS:
            claim_pack.sessions.clear(user_key)
            _send(api, event, attach_quick_reply(
                [TextMessage(text="好的，已取消理賠懶人包。")]))
            return True
        # 明確改用其他功能時結束 session，不攔截
        if premium_checkup.is_trigger(user_text) \
                or family_policies.is_trigger(user_text) \
                or policy_planning.is_trigger(user_text) \
                or preclaim.is_trigger(user_text):
            claim_pack.sessions.clear(user_key)
            return False
        _start_loading(api, event)
        _send_claim_pack(api, event, user_key, user_text)
        return True
    return False


def _prompt_contact_advisor(api: MessagingApi, event) -> None:
    pending_contacts.add(_user_key(event))
    _send(api, event, [TextMessage(text=(
        "好的！👨‍💼 請直接回覆：\n"
        "• 您方便聯繫的時段\n"
        "• 想優先了解哪方面的保障\n\n"
        "（10 分鐘內回覆有效；輸入「取消」可略過）"
    ))])


def _send_unknown_action(api: MessagingApi, event) -> None:
    """未知/失效按鈕的友善可恢復回覆（不空白、不暴露內部錯誤）。"""
    _send(api, event, attach_quick_reply([TextMessage(text=(
        "這個按鈕好像是舊版或已失效 🙏\n"
        "輸入「主選單」看全部功能，或直接打字告訴我想查什麼，"
        "例如「保單健診」「理賠試算」「商品比較」。"))]))


def _dispatch_canonical_action(api: MessagingApi, event, user_key: str,
                               action: str,
                               params: Optional[Dict[str, str]] = None) -> bool:
    """統一 Action Router 派送（Rich Menu/Quick Reply/Flex/文字共用）。

    只派送 registry allowlist 內的 canonical action 到既有 handler；
    回傳 True 表示已處理。
    """
    params = params or {}
    if action == "menu_checkup":
        # 規格 7.3：快速健診（免填個資）為預設入口，使用我的保單為選用入口
        _send(api, event, [quick_checkup.build_entry_card()])
        return True
    if action == "checkup_saved":
        if _require_identified(api, event, "保單健診") and \
                _require_consent(api, event, user_key, "保單健診"):
            _run_checkup(api, event, user_key)
        return True
    if action in ("checkup_quick", "qc_set"):
        _handle_quick_checkup(api, event, user_key, action, params)
        return True
    if action.startswith("privacy_"):
        _handle_privacy_action(api, event, user_key, action, params)
        return True
    if action == "menu_claim_calc":
        if _require_consent(api, event, user_key, "理賠試算"):
            _start_claim_assist(api, event, user_key)
        return True
    if action == "menu_product_cmp":
        _set_product_context(user_key)
        _send(api, event, attach_quick_reply(
            compare_handler.entry_messages(user_key)))
        return True
    if action == "menu_my_policies":
        if _require_identified(api, event, "我的保單") and \
                _require_consent(api, event, user_key, "我的保單"):
            _send(api, event, attach_quick_reply([build_my_policies_card(
                _load_user_policy_rows(user_key),
                display_name=_display_name(api, event, user_key))]))
        return True
    if action == "menu_claim_guide":
        # 通用資訊，不需同意/綁定；試算與文件清單由卡內按鈕進既有流程
        _send(api, event, attach_quick_reply([build_claim_guide_card()]))
        return True
    if action == "menu_advisor":
        if _require_consent(api, event, user_key, "找顧問"):
            _prompt_contact_advisor(api, event)
        return True
    if action == "menu_clauses":
        _send(api, event, attach_quick_reply([
            TextMessage(text="請先點選要查詢的保單商品，或直接打字問條款問題（註明保險公司）："),
            build_policy_selector_menu(registry.policies.values()),
        ]))
        return True
    if action == "menu_premium_calc":
        # 主選單保費試算格 feature flag 關閉：誠實說明，不假裝可試算。
        # 商品比較內既有官方費率試算保留（有官方費率表才顯示數字）。
        _send(api, event, attach_quick_reply([TextMessage(text=(
            "主選單的「保費試算」尚未開放（官方費率資料核實中）🙏\n"
            "想查參考保費，可到「商品比較」輸入例如「30歲 男 比較住院日額」，"
            "有官方費率表的商品會顯示試算，沒有的會標示暫無官方費率表。"))]))
        return True
    if action == "flow_cancel":
        preclaim.sessions.clear(user_key)
        claim_pack.sessions.clear(user_key)
        _send(api, event, attach_quick_reply([TextMessage(text=(
            "好的，已取消目前流程。輸入「主選單」可看全部功能。"))]))
        return True
    if action == "policy_upload":
        # 沿用既有授權同步 handler，不強制先進我的保單總覽
        _handle_agent_commands(api, event, user_key, "同步保單")
        return True
    return False


def handle_text_message(api: MessagingApi, event: MessageEvent) -> None:
    user_key = _user_key(event)
    user_text = strip_number_prefix(event.message.text)

    if user_text.lower() in MENU_COMMANDS:
        _send(api, event, attach_quick_reply(
            [build_insurance_main_menu(), _web_menu_link_message()]))
        return

    # V2.1 文字指令（理賠試算/理賠指南/理賠懶人包/商品比較/我的保單）：
    # 在各 session 攔截前處理，避免被進行中的理賠流程吃掉；
    # 與 Rich Menu/按鈕走同一 canonical Router。
    canonical_text_action = menu_registry.TEXT_ACTION_MAP.get(user_text)
    if canonical_text_action:
        _dispatch_canonical_action(api, event, user_key, canonical_text_action)
        return

    if user_text in ("看為什麼", "🤔 看為什麼", "看詳細說明", "📖 看詳細說明"):
        layer = "reason" if "為什麼" in user_text else "detail"
        kind = plain_reply.details.last_kind(user_key) or ""
        if kind not in ("education", "product_compare") and kind and \
                not _require_consent(api, event, user_key, "詳細說明"):
            return
        _send_detail(api, event, user_key, kind, layer)
        return

    if user_text in PRIVACY_COMMANDS:
        _send(api, event, [privacy.build_privacy_card(consented=_has_consent(user_key))])
        return

    if user_text in DISCLAIMER_COMMANDS:
        _send(api, event, attach_quick_reply([privacy.build_disclaimer_card()]))
        return

    if user_text in CONSENT_COMMANDS and not _has_consent(user_key):
        _record_consent(user_key)
        _run_flywheel_actions(flywheel_db.log_event(user_key, "follow"),
                              from_event=True)
        _send(api, event, attach_quick_reply([
            TextMessage(text="✅ 感謝您的同意！現在可以使用保單健診、照片建檔、理賠預審等全部功能。"),
            build_insurance_main_menu(),
        ]))
        return

    if user_text in DELETE_DATA_COMMANDS:
        is_agent = bool(flywheel_db.get_agent(user_key))
        _send(api, event, [privacy.build_delete_confirm_card(is_agent=is_agent)])
        return

    if user_text in TERMS_VERSION_COMMANDS:
        _send(api, event, attach_quick_reply([TextMessage(text=_terms_version_text())]))
        return

    if user_text in TERMS_COMMANDS:
        _send(api, event, attach_quick_reply([
            TextMessage(text="請先點選要查詢的保單商品，或直接打字問條款問題（註明保險公司）："),
            build_policy_selector_menu(registry.policies.values()),
        ]))
        return

    product_cmd = product_catalog.parse_product_command(user_text)
    if product_cmd is not None:
        _set_product_context(user_key, product_cmd.get("category") or "")
        if product_cmd.get("kind") == "compare":
            _save_detail(user_key, "product_compare", "商品比較",
                         detail=product_catalog.comparison_detail_text(
                             product_cmd["category"]))
        if product_cmd.get("kind") == "categories":
            # v3：商品查詢入口先出需求情境；「其他類型」接312款類別卡
            _send(api, event, attach_quick_reply(
                compare_handler.entry_messages(user_key)))
        else:
            _send(api, event, attach_quick_reply(
                product_catalog.messages_for_command(product_cmd)))
        return

    if user_text in CONTACT_COMMANDS:
        if _require_consent(api, event, user_key, "找顧問"):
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

    if user_text == "保障彙總" or user_text.startswith("保障彙總建檔"):
        if _require_identified(api, event, "保障彙總") and \
                _require_consent(api, event, user_key, "保障彙總"):
            _handle_benefit_summary_text(api, event, user_key, user_text)
        return

    if user_text in CHECKUP_COMMANDS:
        if _require_identified(api, event, "保單健診") and \
                _require_consent(api, event, user_key, "保單健診"):
            _run_checkup(api, event, user_key)
        return

    if _handle_planning_text(api, event, user_key, user_text):
        return

    if _handle_premium_text(api, event, user_key, user_text):
        return

    if _handle_family_text(api, event, user_key, user_text):
        return

    if _handle_claim_pack_text(api, event, user_key, user_text):
        return

    if _handle_agent_commands(api, event, user_key, user_text):
        return

    if insurance_education.is_trigger(user_text):
        _send(api, event, attach_quick_reply(
            [insurance_education.build_topic_card()]))
        return

    if insurance_education.is_concern_text(user_text):
        _start_loading(api, event)
        _save_detail(user_key, "education", "為什麼需要保險",
                     detail=insurance_education.concern_text(
                         insurance_education.match_concern(user_text)))
        _send(api, event, attach_quick_reply([
            TextMessage(text=to_line_text(
                insurance_education.respond_to_concern(user_text))),
            insurance_education.build_next_step_card(include_detail=True),
        ]))
        return

    # 自由文字意圖路由（理賠流程外）：個人保障直答 > 明確條款/理賠試算放行
    # > 無法判斷先確認意圖。等待顧問聯絡回覆時，純回覆文字先登記聯絡需求，
    # 明確問題（個人保障/條款/理賠）不被聯絡登記攔截。
    if not preclaim.sessions.get(user_key):
        plain_reply_text = (
            personal_query.classify_personal_query(user_text) is None
            and not preclaim.is_trigger(user_text)
            and not _is_explicit_terms_question(user_key, user_text)
            and not preclaim_calc.is_amount_question(user_text))
        if pending_contacts.is_active(user_key) and plain_reply_text:
            pending_contacts.pop_if_active(user_key)
            if user_text in CANCEL_COMMANDS:
                _send(api, event, [TextMessage(text="好的，已取消專人聯絡登記。")])
            else:
                _record_contact(user_key, user_text)
                _send(api, event, [TextMessage(text="✅ 已收到您的諮詢需求，專人會在您方便的時段與您聯繫！")])
            return
        if _handle_free_text_intent(api, event, user_key, user_text):
            return

    if (preclaim.is_trigger(user_text) or preclaim.sessions.get(user_key)
            or (preclaim_calc.is_amount_question(user_text)
                and not _explicit_product_mentioned(user_text))) \
            and not _require_consent(api, event, user_key, "理賠協助"):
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
    # 統一 Action Router：act= canonical 與舊 action= 相容映射先派送；
    # 未知 act/重複鍵/超長回友善可恢復訊息；既有 action= 細部流程
    # （compare_*、plan_answer 等）parse 回 (None, ..., None) 不攔截，
    # 落到下方既有 handler 原樣運作。
    canonical_action, _router_params, router_error = \
        menu_registry.parse_postback(event.postback.data)
    if router_error:
        logger.warning("postback 路由拒絕：%s", router_error)
        _send_unknown_action(api, event)
        return
    if canonical_action:
        _dispatch_canonical_action(api, event, user_key, canonical_action,
                                   _router_params)
        return
    params = parse_qs(event.postback.data)
    action = params.get("action", [""])[0]

    if action == "privacy_consent":
        _record_consent(user_key)
        _run_flywheel_actions(flywheel_db.log_event(user_key, "follow"),
                              from_event=True)
        _send(api, event, attach_quick_reply([
            TextMessage(text="✅ 感謝您的同意！現在可以使用保單健診、照片建檔、理賠預審等全部功能。"),
            build_insurance_main_menu(),
        ]))
        return

    # 舊「確定刪除」卡（action=delete_my_data_confirm）已由 menu_registry
    # 映射到 privacy_manage：只開啟範圍選擇與二次確認，不再一鍵刪除。

    if action == "delete_my_data_cancel":
        _send(api, event, attach_quick_reply(
            [TextMessage(text="好的，已取消刪除，您的資料完整保留。")]))
        return

    if action == "edu_menu":
        _send(api, event, attach_quick_reply(
            [insurance_education.build_topic_card()]))
        return

    if action == "show_detail":
        kind = params.get("kind", [""])[0]
        if kind not in ("education", "product_compare") and \
                not _require_consent(api, event, user_key, "詳細說明"):
            return
        _send_detail(api, event, user_key, kind,
                     params.get("layer", ["detail"])[0])
        return

    if action == "edu_topic":
        topic = params.get("topic", [""])[0]
        _save_detail(user_key, "education", "為什麼需要保險",
                     detail=insurance_education.topic_detail_text(topic))
        _send(api, event, attach_quick_reply(
            insurance_education.messages_for_topic(topic)))
        return

    if action == "edu_concern":
        code = params.get("code", [""])[0]
        _save_detail(user_key, "education", "為什麼需要保險",
                     detail=insurance_education.concern_text(code))
        _send(api, event, attach_quick_reply(
            insurance_education.messages_for_concern(code)))
        return

    if action == "start_planning":
        if _require_consent(api, event, user_key, "保單規劃"):
            _start_planning(api, event, user_key)
        return

    if action == "plan_answer":
        if not _require_consent(api, event, user_key, "保單規劃"):
            return
        if not _handle_planning_answer(api, event, user_key,
                                       params.get("step", [""])[0],
                                       params.get("value", [""])[0]):
            _start_planning(api, event, user_key)
        return


    if action == "premium_checkup":
        if _require_consent(api, event, user_key, "保費體檢"):
            _run_premium_checkup(api, event, user_key)
        return

    if action == "premium_health_check":
        if not _require_consent(api, event, user_key, "保費體檢"):
            return
        premium_checkup.health_sessions.start(user_key)
        _send(api, event, [premium_checkup.build_health_card()])
        return

    if action == "health_toggle":
        if not _require_consent(api, event, user_key, "保費體檢"):
            return
        if premium_checkup.health_sessions.get(user_key) is None:
            premium_checkup.health_sessions.start(user_key)
        checked = premium_checkup.health_sessions.toggle(
            user_key, params.get("item", [""])[0]) or set()
        _send(api, event, [premium_checkup.build_health_card(checked)])
        return

    if action in ("health_done", "health_none"):
        if not _require_consent(api, event, user_key, "保費體檢"):
            return
        session = premium_checkup.health_sessions.get(user_key) or {}
        checked = set() if action == "health_none" else set(session.get("checked") or [])
        premium_checkup.health_sessions.clear(user_key)
        _save_detail(user_key, "premium", "保費體檢",
                     detail=premium_checkup.evaluate_health(checked))
        _send(api, event, attach_quick_reply([
            TextMessage(text=to_line_text(
                premium_checkup.short_health_text(checked))),
            plain_reply.build_detail_card("premium", "保費體檢", has_reason=False),
        ]))
        return

    if action == "family_menu":
        if _require_consent(api, event, user_key, "家庭保單"):
            _send_family_overview(api, event, user_key)
        return

    if action == "family_assign_start":
        if _require_consent(api, event, user_key, "家庭保單"):
            _start_family_assign(api, event, user_key)
        return

    if action == "family_assign_policy":
        if not _require_consent(api, event, user_key, "家庭保單"):
            return
        session = family_policies.sessions.get(user_key) or {}
        policies = session.get("policies") or flywheel_db.user_policies(user_key)
        try:
            policy = policies[int(params.get("idx", ["-1"])[0])]
        except (ValueError, IndexError):
            _start_family_assign(api, event, user_key)
            return
        family_policies.sessions.start(
            user_key, "assign_member", policies=policies, policy_id=policy.get("id"))
        members = flywheel_db.household_members(user_key)
        _send(api, event, [family_policies.build_assign_member_card(members)])
        return

    if action == "family_assign_member":
        if not _require_consent(api, event, user_key, "家庭保單"):
            return
        session = family_policies.sessions.get(user_key) or {}
        member_id = params.get("member_id", ["self"])[0]
        family_policies.sessions.update(
            user_key, state="assign_applicant",
            member_id=None if member_id == "self" else member_id)
        _send(api, event, [family_policies.build_assign_applicant_card()])
        return

    if action == "family_assign_applicant":
        if not _require_consent(api, event, user_key, "家庭保單"):
            return
        session = family_policies.sessions.get(user_key) or {}
        who = params.get("who", ["self"])[0]
        members = flywheel_db.household_members(user_key)
        member = next((m for m in members
                       if m["id"] == session.get("member_id")), None)
        applicant = {"self": "本人", "parent": "父母", "spouse": "配偶",
                     "other": "其他家人"}.get(who)
        if who == "insured":
            applicant = member["name"] if member else "本人"
        ok = flywheel_db.assign_policy_insured(
            user_key, session.get("policy_id") or "",
            session.get("member_id"), applicant_label=applicant or "本人")
        family_policies.sessions.clear(user_key)
        if not ok:
            _send(api, event, [TextMessage(text="歸戶失敗，請輸入「指定保單歸戶」重試。")])
            return
        _send_family_overview(
            api, event, user_key,
            prefix_text="✅ 已完成保單歸戶，以下是更新後的家庭總覽：")
        return

    if action in ("claim_pack_start", "start_preclaim", "start_claim_assist"):
        if _require_consent(api, event, user_key, "理賠協助"):
            _start_claim_assist(api, event, user_key)
        return

    if action in ("ask_agent_preclaim", "notify_agent_care"):
        if not _require_consent(api, event, user_key, "理賠協助"):
            return
        session = preclaim.sessions.get(user_key) or {}
        _record_contact(user_key, f"理賠預審顧問協助：{session.get('scenario','')}／{session.get('detail','')}")
        _send(api, event, [TextMessage(text="✅ 已通知專屬顧問，會盡快與您聯繫協助核對條款與文件。")])
        return

    if action == "run_policy_checkup":
        if _require_consent(api, event, user_key, "保單健診"):
            _run_checkup(api, event, user_key)
        return

    if action.startswith("compare_"):
        _set_product_context(user_key)
        _send(api, event, attach_quick_reply(
            compare_handler.handle(user_key, params)))
        return

    if action == "product_categories":
        _set_product_context(user_key)
        _send(api, event, attach_quick_reply(
            compare_handler.entry_messages(user_key)))
        return

    if action == "product_more":
        _last, last_category = _get_product_context(user_key)
        category = params.get("cat", [""])[0] or last_category
        _set_product_context(user_key, category)
        _send(api, event, attach_quick_reply(
            [product_catalog.build_product_more_card(
                category=category or None)]))
        return

    if action == "product_category":
        category = params.get("cat", [""])[0]
        _set_product_context(user_key, category)
        _send(api, event, attach_quick_reply(
            [product_catalog.build_product_list_card(category)]))
        return

    if action == "product_approved":
        from app import product_pipeline as _pp
        items = _pp.load_approved_products()
        try:
            item = items[int(params.get("idx", ["-1"])[0])]
        except (ValueError, IndexError):
            item = None
        if item:
            _set_product_context(
                user_key, product_catalog.approved_category_of(item))
            _send(api, event, attach_quick_reply(
                [product_catalog.build_approved_products_card([item])]))
        else:
            _send(api, event, [TextMessage(text="找不到該商品資料，請輸入「商品查詢」重新選擇。")])
        return

    if action == "product_detail":
        product = product_catalog.get_product(params.get("id", [""])[0])
        if product:
            _set_product_context(user_key, product.get("category", ""))
            _send(api, event, attach_quick_reply(
                [product_catalog.build_product_detail_card(product)]))
        else:
            _send(api, event, [TextMessage(text="找不到該商品資料，請輸入「商品查詢」重新選擇。")])
        return

    if action == "product_compare":
        category = params.get("cat", [""])[0]
        _set_product_context(user_key, category)
        if category in product_catalog.CATEGORIES:
            _save_detail(user_key, "product_compare", "商品比較",
                         detail=product_catalog.comparison_detail_text(category))
            _send(api, event, attach_quick_reply(
                product_catalog.messages_for_command(
                    {"kind": "compare", "category": category})))
        else:
            _send(api, event, attach_quick_reply(
                [product_catalog.build_category_card(mode="compare")]))
        return

    if action == "product_terms":
        product_id = params.get("id", [""])[0]
        selected = registry.set_user_policy(user_key, product_id)
        if selected:
            memory_manager.sync_policy_context(user_key, product_id)
            _send(api, event, attach_quick_reply([TextMessage(text=(
                f"✅ 已鎖定商品：{_policy_label(selected)}\n"
                "直接打字問條款問題即可，例如「等待期幾天？」「給付上限多少？」"))]))
        else:
            _send(api, event, [TextMessage(text="找不到該商品條款，請輸入「條款查詢」重新選擇。")])
        return

    if action == "terms_query":
        _send(api, event, attach_quick_reply([
            TextMessage(text="請先點選要查詢的保單商品，或直接打字問條款問題（註明保險公司）："),
            build_policy_selector_menu(registry.policies.values()),
        ]))
        return

    if action == "clarify_intent":
        intent = params.get("intent", [""])[0]
        if intent == "personal":
            question = _pop_pending_clarify(user_key)
            query = personal_query.classify_personal_query(question) or \
                personal_query.OVERVIEW_QUERY
            _handle_personal_query(api, event, user_key, query)
        elif intent == "terms":
            _mark_pending_terms(user_key)
            # 保留原問題，選好商品後自動回答，不用重打一次
            _send(api, event, attach_quick_reply([
                TextMessage(text="好，請先點選要查詢的保單商品，選好我直接回答您剛剛的問題："),
                build_policy_selector_menu(registry.policies.values()),
            ]))
        elif intent == "advisor":
            _pop_pending_clarify(user_key)
            if _require_consent(api, event, user_key, "找顧問"):
                _prompt_contact_advisor(api, event)
        else:
            _send(api, event, attach_quick_reply(
                [personal_query.build_clarify_card(
                    _peek_pending_clarify(user_key))]))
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
        if _require_identified(api, event, "保單健診") and \
                _require_consent(api, event, user_key, "保單健診"):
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
            pending_question = _pop_pending_clarify(user_key, terms_only=True)
            if pending_question:
                # 意圖確認後選了商品：鎖定提示併入回答同一包，不用重打、不連發
                _answer_question(
                    api, event, user_key, pending_question,
                    prefix_text=f"✅ 已為您鎖定商品：{_policy_label(selected)}")
                return
            reply_text = (
                f"✅ 已為您鎖定商品：\n{_policy_label(selected)}\n\n"
                "現在您可以直接詢問這張保單的任何條款細節。"
            )
        else:
            reply_text = "找不到該保單資料，請重新選擇。"
    elif action == "guide_upload_policy":
        reply_text = deidentify.UPLOAD_GUIDE_TEXT
    elif action == "contact_advisor":
        if _require_consent(api, event, user_key, "找顧問"):
            _prompt_contact_advisor(api, event)
        return
    else:
        reply_text = "收到您的操作指令，請問有什麼我可以協助您的嗎？"

    _send(api, event, [TextMessage(text=reply_text)])


def _sync_extraction_to_db(extraction, user_key: str) -> None:
    """照片建檔成功後即時把該筆同步進 DB，讓健診（DB 優先）立刻看得到。"""
    if not flywheel_db.enabled or not extraction.is_insurance_document:
        return
    rows = []
    for item in extraction.coverages:
        rows.append({
            "LINE User ID": user_key,
            "保險公司": extraction.insurer or "",
            "保單號碼": mask_policy_number(extraction.policy_number),
            "生效日期": extraction.effective_date or "",
            "繳別": extraction.payment_frequency or "",
            "總保費": extraction.total_premium or "",
            "險種名稱": item.plan_name,
            "主/附約": item.plan_type,
            "保額/計畫別": item.sum_insured,
            "繳費年期": item.payment_term,
            "單項保費": item.premium or "",
            "辨識備註": extraction.missing_or_blurry_notes or "",
        })
    if rows:
        sync_policy_rows(flywheel_db, rows)


def handle_image_message(api: MessagingApi, blob_api: MessagingApiBlob, event: MessageEvent) -> None:
    user_key = _user_key(event)
    if not _require_consent(api, event, user_key, "保單照片建檔"):
        return
    _start_loading(api, event)

    if not config.gemini_configured():
        _send(api, event, [TextMessage(text=(
            "已收到保單照片 📸\n"
            "AI 照片辨識尚未啟用（待設定 GEMINI_API_KEY），本次未建檔、系統也不保存照片本身。\n"
            "條款查詢與選單功能可正常使用，輸入「選單」查看。"
        ))])
        return

    try:
        image_bytes = blob_api.get_message_content(message_id=event.message.id)
    except Exception:
        logger.exception("圖片下載失敗")
        _send(api, event, [TextMessage(text="圖片讀取失敗，請再傳一次。")])
        return

    if claim_pack.sessions.get(user_key):
        try:
            diagnosis_text = claim_pack.parse_certificate_image(image_bytes)
        except Exception:
            logger.exception("診斷書辨識失敗")
            _send(api, event, [TextMessage(text=(
                "診斷書辨識失敗，請改用打字輸入診斷字眼"
                "（例：膽囊切除手術、住院 3 天、自費 6 萬）。"))])
            return
        if not diagnosis_text:
            _send(api, event, [TextMessage(text=(
                "這張看起來不是診斷證明書。請傳診斷書照片，"
                "或打字輸入診斷字眼。"))])
            return
        image_bytes = b""  # 閱後即焚，不保存診斷書照片
        _send_claim_pack(api, event, user_key, diagnosis_text)
        return

    try:
        extraction = parse_policy_image(image_bytes)
    except Exception:
        logger.exception("保單圖片解析失敗")
        _send(api, event, [TextMessage(text="保單圖片解析時發生錯誤，請確認圖片清晰後再試一次。")])
        return
    finally:
        # 閱後即焚：圖片僅在記憶體緩衝辨識，處理完立即釋放、不存檔
        image_bytes = b""

    # 醫療敏感文件阻擋（理賠懶人包 session 已在上方例外處理）
    if getattr(extraction, "is_sensitive_medical_document", False) or \
            deidentify.looks_like_sensitive_medical(extraction.missing_or_blurry_notes):
        _send(api, event, attach_quick_reply(
            [TextMessage(text=deidentify.SENSITIVE_DOC_REPLY)]))
        return

    # 保障彙總截圖：辨識給付項目存 DB（source=photo），不走保單明細建檔。
    # 同意已在上方攔截；存檔前去識別化（不存身分證/完整保單號，見
    # benefit_summary_from_extracted），照片本身不保存。
    if getattr(extraction, "is_benefit_summary", False):
        bs = benefit_summary_mod.benefit_summary_from_extracted(
            user_key, getattr(extraction, "benefit_items", []), source="photo")
        if not bs:
            _send(api, event, attach_quick_reply([TextMessage(text=(
                "這張看起來是保障彙總，但給付項目辨識不清楚，本次未建檔。\n"
                "請傳清晰完整的保障彙總截圖（遮住姓名、身分證字號、保單號碼），"
                "或輸入「保障彙總建檔」逐項輸入。"))]))
            return
        if not flywheel_db.save_benefit_summary(user_key, bs):
            _send(api, event, attach_quick_reply([TextMessage(text=(
                "已辨識保障彙總，但目前資料庫未啟用、無法儲存，本次未建檔，"
                "請稍後再傳一次。"))]))
            return
        _invalidate_checkup_cache(user_key)
        _send(api, event, attach_quick_reply([TextMessage(text=to_line_text(
            f"✅ 已依截圖建檔保障彙總 {len(bs.items)} 項，請核對金額是否正確：\n"
            + benefit_summary_mod.format_benefit_summary_text(bs)
            + "\n若有誤，請重傳清晰截圖，或輸入「保障彙總建檔」逐項修正；"
              "核對無誤後輸入「保單健診」，健診改依實際給付判斷。"))]))
        return

    saved_rows = 0
    sheet_failed = False
    if sheets_exporter and extraction.is_insurance_document:
        try:
            saved_rows = sheets_exporter.append_policy_extraction(
                extraction=extraction, user_id=user_key,
                display_name=_display_name(api, event, user_key))
        except Exception:
            logger.exception("Google Sheets 寫入失敗")
            sheet_failed = True

    if saved_rows > 0:
        _invalidate_checkup_cache(user_key)
        try:
            _sync_extraction_to_db(extraction, user_key)
        except Exception:
            logger.exception("照片建檔同步 DB 失敗（Sheets 已建檔，cron 會再同步）")
    reply_text = format_policy_extraction_message(extraction, saved_rows=saved_rows)
    if saved_rows > 0:
        reply_text += "\n\n💡 輸入「保單健診」即可查看您目前的總保費與保障結構分析。"
    elif sheet_failed:
        reply_text += "\n\n⚠️ 本次結果寫入試算表失敗，尚未建檔，請稍後重新上傳。"

    _send(api, event, [TextMessage(text=to_line_text(reply_text))])


def _log_flywheel_event(event) -> None:
    """把事件寫入資料庫飛輪並執行事件型規則的推播動作（無 DB 時 no-op）。

    未同意隱私告知前不記錄事件（不建用戶列、不累計分數、不通知顧問）；
    同意當下會補記 follow 事件。顧問本人操作（註冊/額度）不經此路徑計分。
    """
    if not flywheel_db.enabled:
        return
    user_key = _user_key(event)
    if not _has_consent(user_key):
        return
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
        _run_flywheel_actions(actions, from_event=True)
    except Exception:
        logger.exception("飛輪事件處理失敗")


def _action_push_priority(action: dict) -> str:
    """推播優先序：繳費提醒/顧問警報/核保催件=高；行銷喚醒/旅平卡位/歡迎=低。"""
    kind = (action.get("flex") or {}).get("kind", "")
    if kind in ("r07_reactivation", "r04_travel"):
        return "low"
    if action.get("type") == "notify_agent" or kind in ("r02_agent_alert", "r05_billing"):
        return "high"
    return "high"  # R08 核保催補件等服務型通知


def _run_flywheel_actions(actions, from_event: bool = False) -> None:
    """執行飛輪推播，一位收件人一包（不連發轟炸）。

    事件觸發（好友剛傳訊息）只通知顧問，不主動 push 好友——回覆已在
    同一輪送出，送完等好友回覆；好友向通知（歡迎/旅平卡位）只走
    每日排程評估。排程多個 action 同收件人合併成一則 carousel/文字。
    LINE push 免費額度每月 200 則（reply 不計），低優先接近上限先停。
    """
    if not actions:
        return
    grouped: Dict[str, dict] = {}
    for a in actions:
        if a.get("type") == "welcome_agent_card" and a.get("to"):
            a = {**a, "type": "send_user", "priority": "low",
                 "text": f"歡迎加入！您的專屬顧問是 {a.get('agent_name', '顧問')}，"
                         "有任何保障問題都可以直接在這裡詢問。"}
        if a.get("type") not in ("notify_agent", "send_user") or not a.get("to"):
            continue
        if from_event and a.get("type") == "send_user":
            continue  # 同一輪已回覆好友，不再主動連發
        priority = a.get("priority") or _action_push_priority(a)
        kind = (a.get("flex") or {}).get("kind") or a.get("type", "")
        # R02：只在此時呼叫 Gemini 產生開場白/缺口摘要，失敗用模板不擋通知
        if (a.get("flex") or {}).get("kind") == "r02_agent_alert" and "icebreaker" not in a:
            summary = _preclaim_policy_summary(a.get("user_line_id", "")) or \
                flywheel_db.user_policy_summary(a.get("user_line_id", ""))
            a["icebreaker"], a["gap_summary"] = notifications.generate_icebreaker(
                a.get("event_type", ""), a.get("lead_score", 0), summary)
        flex_msg = notifications.build_flex_for_action(a)
        message = flex_msg or (TextMessage(text=a["text"]) if a.get("text") else None)
        if message is None:
            continue
        bucket = grouped.setdefault(a["to"], {"messages": [], "fallback": [],
                                               "priority": priority, "kind": kind})
        bucket["messages"].append(message)
        if flex_msg is not None and a.get("text"):
            bucket["fallback"].append(TextMessage(text=a["text"]))
        if priority == "high":
            bucket["priority"] = "high"
    if not grouped:
        return
    with ApiClient(configuration) as api_client:
        api = MessagingApi(api_client)
        for to, bucket in grouped.items():
            try:
                _push_message(api, to, bucket["messages"],
                              priority=bucket["priority"], kind=bucket["kind"])
            except Exception:
                logger.exception("飛輪 Flex 推播失敗，改用純文字備援 to=%s", to)
                if bucket["fallback"]:
                    try:
                        _push_message(api, to, bucket["fallback"],
                                      priority=bucket["priority"],
                                      kind=bucket["kind"])
                    except Exception:
                        logger.exception("飛輪推播失敗 to=%s", to)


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
                event_id = getattr(event, "webhook_event_id", None)
                if event_id:
                    event_dedupe.discard(str(event_id))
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


@app.get("/menu", response_class=HTMLResponse)
def web_menu():
    """平板/電腦可用的網頁選單頁（LINE 圖文選單僅手機 App 顯示）。"""
    return HTMLResponse(content=build_web_menu_html())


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
