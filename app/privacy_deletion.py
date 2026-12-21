"""自主刪除與個資管理（規格 §7.7）。

流程：個資管理 → 選範圍 → 顯示影響與例外（建立單次、短效確認碼）
→ 本人按「確認刪除（無法復原）」→ 伺服器原子性消耗確認碼（綁定本人、
範圍、資料版本、期限）→ 逐項刪除 → 依實際結果回報狀態。

- 確認碼只存 SHA-256 雜湊；本人只存受控 subject reference（雜湊），
  不存原始 LINE ID、保單內容或醫療資料。
- 同一確認碼只能被消耗一次：重複點擊、Webhook 重送、不同 instance
  同時處理都只會有一個執行者（DB 以條件式 UPDATE 原子搶占）。
- 資料版本（revision）變了就不執行，請本人重新確認影響。
- 刪除絕不由 AI 或自然語言直接觸發；文字只開啟個資管理頁。
"""
from __future__ import annotations

import hashlib
import logging
import secrets
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

CONFIRMATION_TTL = timedelta(minutes=10)

PENDING = "pending_confirmation"
PROCESSING = "processing"
COMPLETED = "completed"
PARTIAL = "partially_completed"
FAILED = "failed_retryable"
CANCELLED = "cancelled"
STATUSES = (PENDING, PROCESSING, COMPLETED, PARTIAL, FAILED, CANCELLED)

STATUS_LABELS = {
    PENDING: "等待你確認",
    PROCESSING: "處理中",
    COMPLETED: "已完成",
    PARTIAL: "部分完成",
    FAILED: "失敗，可以再試一次",
    CANCELLED: "已取消",
}

# 需要二次確認的刪除範圍（清除本次健診暫存另走 privacy_clear_temp，直接執行）。
SCOPES: Dict[str, dict] = {
    "checkup_reports": {
        "label": "刪除健診紀錄",
        "removes": "健診結果快取、健診說明暫存與進行中的健診問答。",
        "keeps": "已建檔的保單、保障彙總、顧問留言都保留。",
    },
    "all_saved_personal_data": {
        "label": "刪除所有已儲存個人資料",
        "removes": ("保單明細（試算表與資料庫）、保障彙總、家人資料、理賠預審紀錄、"
                    "互動紀錄與標籤、諮詢需求紀錄、隱私同意紀錄，以及所有對話暫存。"),
        "keeps": "公開商品與條款資料、無法識別個人的統計不受影響。",
        "lose": "之後使用健診、我的保單等功能要重新同意並重新建檔。",
    },
}

EXCEPTIONS_TEXT = (
    "Carol 無法代為刪除：LINE 聊天紀錄（由 LINE 保存）、已轉給保險公司或顧問"
    "外部系統的資料（需另向對方申請）。系統備份依服務的備份週期處理，"
    "期限以營運單位核定為準。"
)

DONE_STEP_VALUES = {"done", "not_stored", "not_applicable"}


def subject_ref(user_key: str) -> str:
    return hashlib.sha256(f"carol-privacy:{user_key}".encode()).hexdigest()


def _hash(token: str) -> str:
    return hashlib.sha256(f"carol-confirm:{token}".encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass
class DeletionJob:
    request_id: str
    subject: str
    scope: str
    status: str
    revision: str
    confirmation_hash: str
    expires_at: datetime
    created_at: datetime = field(default_factory=_now)
    completed_at: Optional[datetime] = None
    steps: Dict[str, str] = field(default_factory=dict)
    error_code: Optional[str] = None


def overall_status(steps: Dict[str, str]) -> str:
    if not steps:
        return FAILED
    failed = [k for k, v in steps.items() if v not in DONE_STEP_VALUES]
    if not failed:
        return COMPLETED
    if any(v == "done" for v in steps.values()):
        return PARTIAL
    return FAILED


# ---------------------------------------------------------------- stores
class MemoryDeletionStore:
    """DB 未啟用時的備援（單一 instance 內有效，重啟即失效）。"""

    def __init__(self):
        self._jobs: Dict[str, DeletionJob] = {}
        self._lock = threading.Lock()

    def create(self, job: DeletionJob) -> None:
        with self._lock:
            self._jobs[job.confirmation_hash] = replace(job, steps=dict(job.steps))

    def claim(self, cid_hash: str, subject: str, now: datetime) -> Tuple[Optional[DeletionJob], str]:
        with self._lock:
            job = self._jobs.get(cid_hash)
            if job is None or job.subject != subject:
                return None, "not_found"
            if job.status != PENDING:
                return replace(job), "already"
            if _aware(job.expires_at) <= now:
                job.status = CANCELLED
                job.error_code = "expired"
                return replace(job), "expired"
            job.status = PROCESSING
            return replace(job), "claimed"

    def finish(self, job: DeletionJob) -> None:
        with self._lock:
            self._jobs[job.confirmation_hash] = replace(job, steps=dict(job.steps))

    def cancel(self, cid_hash: str, subject: str) -> Optional[DeletionJob]:
        with self._lock:
            job = self._jobs.get(cid_hash)
            if job is None or job.subject != subject:
                return None
            if job.status == PENDING:
                job.status = CANCELLED
                job.error_code = "user_cancelled"
            return replace(job)

    def latest(self, subject: str) -> Optional[DeletionJob]:
        with self._lock:
            jobs = [j for j in self._jobs.values()
                    if j.subject == subject and j.status != PENDING]
            if not jobs:
                return None
            return replace(max(jobs, key=lambda j: j.created_at))


class SqlDeletionStore:
    """PostgreSQL / SQLite：條件式 UPDATE 原子搶占確認碼。"""

    def __init__(self, db):
        self.db = db

    @staticmethod
    def _to_job(row) -> DeletionJob:
        return DeletionJob(
            request_id=row.request_id, subject=row.subject_ref, scope=row.scope,
            status=row.status, revision=row.revision,
            confirmation_hash=row.confirmation_hash,
            expires_at=_aware(row.expires_at), created_at=_aware(row.created_at),
            completed_at=_aware(row.completed_at), steps=dict(row.steps or {}),
            error_code=row.error_code)

    def create(self, job: DeletionJob) -> None:
        from app.db import PrivacyDeletionRequest as M
        with self.db.Session() as s:
            s.add(M(request_id=job.request_id, subject_ref=job.subject,
                    scope=job.scope, status=job.status, revision=job.revision,
                    confirmation_hash=job.confirmation_hash,
                    expires_at=job.expires_at, created_at=job.created_at,
                    steps={}))
            s.commit()

    def claim(self, cid_hash: str, subject: str, now: datetime) -> Tuple[Optional[DeletionJob], str]:
        from sqlalchemy import select, update
        from app.db import PrivacyDeletionRequest as M
        with self.db.Session() as s:
            result = s.execute(
                update(M)
                .where(M.confirmation_hash == cid_hash, M.subject_ref == subject,
                       M.status == PENDING, M.expires_at > now)
                .values(status=PROCESSING)
                .execution_options(synchronize_session=False))
            s.commit()
            row = s.scalar(select(M).where(M.confirmation_hash == cid_hash))
            if row is None or row.subject_ref != subject:
                return None, "not_found"
            if result.rowcount == 1:
                return self._to_job(row), "claimed"
            if row.status == PENDING:  # 未搶到且仍 pending → 已過期
                row.status = CANCELLED
                row.error_code = "expired"
                s.commit()
                return self._to_job(row), "expired"
            return self._to_job(row), "already"

    def finish(self, job: DeletionJob) -> None:
        from sqlalchemy import select
        from app.db import PrivacyDeletionRequest as M
        with self.db.Session() as s:
            row = s.scalar(select(M).where(M.request_id == job.request_id))
            if row is None:
                return
            row.status = job.status
            row.steps = dict(job.steps)
            row.error_code = job.error_code
            row.completed_at = job.completed_at
            s.commit()

    def cancel(self, cid_hash: str, subject: str) -> Optional[DeletionJob]:
        from sqlalchemy import select
        from app.db import PrivacyDeletionRequest as M
        with self.db.Session() as s:
            row = s.scalar(select(M).where(M.confirmation_hash == cid_hash))
            if row is None or row.subject_ref != subject:
                return None
            if row.status == PENDING:
                row.status = CANCELLED
                row.error_code = "user_cancelled"
                s.commit()
            return self._to_job(row)

    def latest(self, subject: str) -> Optional[DeletionJob]:
        from sqlalchemy import select
        from app.db import PrivacyDeletionRequest as M
        with self.db.Session() as s:
            row = s.scalar(select(M).where(M.subject_ref == subject,
                                           M.status != PENDING)
                           .order_by(M.created_at.desc()).limit(1))
            return self._to_job(row) if row else None


# ---------------------------------------------------------------- service
Executor = Callable[[str, str], Dict[str, str]]
RevisionFn = Callable[[str, str], str]


class PrivacyDeletionService:
    def __init__(self, store_provider: Callable[[], object], executor: Executor,
                 revision_fn: RevisionFn, ttl: timedelta = CONFIRMATION_TTL):
        self.store_provider = store_provider
        self.executor = executor
        self.revision_fn = revision_fn
        self.ttl = ttl

    @property
    def store(self):
        return self.store_provider()

    def review(self, user_key: str, scope: str) -> Tuple[str, DeletionJob]:
        """建立單次、短效確認碼；回傳 (確認碼明文, job)。明文只放進確認卡按鈕。"""
        if scope not in SCOPES:
            raise ValueError("unknown scope")
        token = secrets.token_urlsafe(16)
        now = _now()
        job = DeletionJob(
            request_id=secrets.token_hex(16), subject=subject_ref(user_key),
            scope=scope, status=PENDING,
            revision=str(self.revision_fn(scope, user_key)),
            confirmation_hash=_hash(token), expires_at=now + self.ttl,
            created_at=now)
        self.store.create(job)
        return token, job

    def confirm(self, user_key: str, token: str) -> Tuple[str, Optional[DeletionJob]]:
        """消耗確認碼並執行；回傳 (outcome, job)。

        outcome：claimed 後依結果為 completed/partially_completed/
        failed_retryable；或 not_found / expired / already / revision_changed。
        """
        store = self.store
        job, outcome = store.claim(_hash(token or ""), subject_ref(user_key), _now())
        if outcome != "claimed":
            return outcome, job
        try:
            current = str(self.revision_fn(job.scope, user_key))
        except Exception:
            logger.exception("刪除前讀取資料版本失敗")
            current = None
        if current != job.revision:
            job.status = CANCELLED
            job.error_code = "revision_changed"
            job.completed_at = _now()
            store.finish(job)
            return "revision_changed", job
        try:
            steps = self.executor(job.scope, user_key)
            job.steps = {k: str(v) for k, v in steps.items()}
            job.status = overall_status(job.steps)
            job.error_code = None if job.status == COMPLETED else "step_failed"
        except Exception:
            logger.exception("刪除工作執行失敗 request=%s", job.request_id)
            job.status = FAILED
            job.error_code = "executor_error"
        job.completed_at = _now()
        store.finish(job)
        logger.info("刪除工作 request=%s scope=%s status=%s",
                    job.request_id, job.scope, job.status)
        return job.status, job

    def cancel(self, user_key: str, token: str) -> Optional[DeletionJob]:
        return self.store.cancel(_hash(token or ""), subject_ref(user_key))

    def latest(self, user_key: str) -> Optional[DeletionJob]:
        return self.store.latest(subject_ref(user_key))
