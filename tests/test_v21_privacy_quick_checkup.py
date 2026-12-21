"""V2.1 §7.3 快速健診（免填個資）、§7.7 自主刪除、§6.1 事件重試。

對應驗收：PRIV-01/03/04/06/07/09、SEC-01/02、RT-03/05（單機範圍）。
"""
import re
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest
from linebot.v3.webhooks import (
    GroupSource, PostbackContent, PostbackEvent, UserSource,
)

import app.db as dbmod
import app.main as main
from app import menu_registry as reg
from app import privacy_deletion as pdel
from app import quick_checkup as qc

_seq = [90000]


def _eid():
    _seq[0] += 1
    return f"pq{_seq[0]}"


def pb(data, user="UQ1", source=None, eid=None):
    return PostbackEvent(
        type="postback", mode="active", timestamp=0,
        webhook_event_id=eid or _eid(), reply_token="t",
        delivery_context={"isRedelivery": False},
        source=source or UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data))


def run(event):
    main._dispatch(SimpleNamespace(), SimpleNamespace(), event)


def flat(msgs) -> str:
    return "\n".join(getattr(m, "text", None) or str(m.to_dict()) for m in msgs)


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda uid: [])
    main.event_dedupe.clear()
    for user in ("UQ1", "UQ2", "UQX"):
        qc.store.clear(user)
    yield out


@pytest.fixture
def db(monkeypatch):
    d = dbmod.Database("sqlite://")
    d.init()
    monkeypatch.setattr(main, "flywheel_db", d)
    return d


def review_token(sent, user="UQ1", scope="all_saved_personal_data"):
    run(pb(f"act=privacy_delete_review&scope={scope}", user=user))
    return re.search(r"act=privacy_delete_confirm&cid=([A-Za-z0-9_-]+)",
                     flat(sent[-1])).group(1)


# ---------------------------------------------------------------- 快速健診
def test_quick_checkup_no_consent_no_pii_no_persistence(sent, db, monkeypatch):
    """PRIV-01/03：未同意、未綁定也能完成；不問識別欄位；不寫 DB/試算表。"""
    monkeypatch.setattr(main, "_has_consent", lambda uid: False)
    calls = []

    class SpySheets:
        def __getattr__(self, name):
            calls.append(name)
            return lambda *a, **k: None

    monkeypatch.setattr(main, "sheets_exporter", SpySheets())
    run(pb("act=checkup_quick"))
    for code, tier in zip(qc.FIELD_CODES, ("below", "mid", "unknown", "none")):
        rev = qc.store.get("UQ1").revision
        run(pb(f"act=qc_set&f={code}&v={tier}&rev={rev}"))
    asked = "\n".join(flat(m) for m in sent[:-1])
    for field in ("姓名", "身分證", "電話", "地址", "生日", "保單號"):
        assert field not in asked.replace("不必填姓名或身分證字號", "")
    result = flat(sent[-1])
    assert "快速健診結果" in result
    assert "優先補強順序：壽險、醫療實支、癌症" in result      # none > below > mid
    assert "未提供／待確認，不判定為沒有保障" in result       # 意外選不確定
    assert "不保證理賠" in result
    assert qc.store.get("UQ1") is None                        # 結果後立即清除
    with db.Session() as s:
        assert s.query(dbmod.Policy).count() == 0
        assert s.query(dbmod.BenefitSummaryRecord).count() == 0
    assert calls == []


def test_quick_checkup_stale_and_expired_buttons(sent):
    """RT-03：舊按鈕（revision 不符）拒絕；逾時後提示重新開始。"""
    run(pb("act=checkup_quick"))
    run(pb("act=qc_set&f=med&v=ok&rev=0"))
    run(pb("act=qc_set&f=cancer&v=ok&rev=0"))  # 舊畫面重送
    assert "按鈕是舊的" in flat(sent[-1])
    assert qc.store.get("UQ1").answers == {"med": "ok"}
    qc.store.clear("UQ1")
    run(pb("act=qc_set&f=cancer&v=ok&rev=1"))
    assert "逾時" in flat(sent[-1])


def test_quick_checkup_sessions_isolated(sent):
    """CMP-04 類：兩位使用者 session 隔離。"""
    run(pb("act=checkup_quick", user="UQ1"))
    run(pb("act=checkup_quick", user="UQ2"))
    run(pb("act=qc_set&f=med&v=none&rev=0", user="UQ1"))
    assert qc.store.get("UQ2").answers == {}


def test_personal_features_blocked_in_group(sent):
    """SEC-02：群組觸發個人功能不顯示內容。"""
    group = GroupSource(type="group", group_id="G1", user_id="UQ1")
    for data in ("act=checkup_quick", "act=privacy_manage",
                 "act=privacy_delete_review&scope=all_saved_personal_data",
                 "act=privacy_delete_status"):
        run(pb(data, source=group))
        assert "一對一聊天室" in flat(sent[-1])
    assert qc.store.get("UQ1") is None


def test_quick_checkup_store_expiry():
    store = qc.QuickCheckupStore(idle_ttl=-1)
    store.start("U")
    assert store.get("U") is None


# ---------------------------------------------------------------- 路由參數
@pytest.mark.parametrize("data,error", [
    ("act=qc_set&f=med&v=none", "missing_param"),
    ("act=qc_set&f=salary&v=none&rev=0", "invalid_param"),
    ("act=qc_set&f=med&v=none&rev=0&uid=U2", "unexpected_param"),
    ("act=menu_advisor&uid=U2", "unexpected_param"),
    ("act=privacy_delete_review&scope=everyone", "invalid_param"),
    ("act=privacy_delete_confirm&cid=short", "invalid_param"),
    ("act=privacy_delete_confirm", "missing_param"),
])
def test_parse_rejects_bad_params(data, error):
    assert reg.parse_postback(data)[2] == error


def test_natural_language_and_old_card_never_delete(sent, db, monkeypatch):
    """§7.7.2：自然語言與舊卡只開啟個資管理頁。"""
    calls = []
    monkeypatch.setattr(main, "_delete_my_data", lambda uid: calls.append(uid) or {})
    for text in ("刪除個人資料", "刪除健診紀錄", "刪除我的資料", "個資管理"):
        assert reg.TEXT_ACTION_MAP[text] == "privacy_manage"
    run(pb("action=delete_my_data_confirm"))
    assert "個資管理" in flat(sent[-1]) and calls == []


# ---------------------------------------------------------------- 刪除流程
def test_confirm_is_single_use_and_bound_to_owner(sent, db, monkeypatch):
    """PRIV-06/07、SEC-01：他人確認碼無效；重複確認不重複刪除。"""
    calls = []
    monkeypatch.setattr(main, "_delete_my_data",
                        lambda uid: calls.append(uid) or {})
    token = review_token(sent)
    run(pb(f"act=privacy_delete_confirm&cid={token}", user="UQX"))
    assert "已失效" in flat(sent[-1]) and calls == []
    run(pb(f"act=privacy_delete_confirm&cid={token}"))
    assert calls == ["UQ1"] and "已完成" in flat(sent[-1])
    run(pb(f"act=privacy_delete_confirm&cid={token}"))
    assert calls == ["UQ1"] and "不會重複刪除" in flat(sent[-1])
    run(pb("act=privacy_delete_status"))
    assert "已完成" in flat(sent[-1])
    with db.Session() as s:
        row = s.query(dbmod.PrivacyDeletionRequest).one()
        assert "UQ1" not in row.subject_ref and token not in row.confirmation_hash


def test_expired_and_revision_changed_do_not_delete(sent, db, monkeypatch):
    calls = []
    monkeypatch.setattr(main, "_delete_my_data",
                        lambda uid: calls.append(uid) or {})
    monkeypatch.setattr(main.deletion_service, "ttl", timedelta(seconds=-1))
    token = review_token(sent)
    run(pb(f"act=privacy_delete_confirm&cid={token}"))
    assert "已失效" in flat(sent[-1]) and calls == []
    monkeypatch.setattr(main.deletion_service, "ttl", timedelta(minutes=10))
    token = review_token(sent)
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda uid: [{"x": 1}])
    run(pb(f"act=privacy_delete_confirm&cid={token}"))
    assert "資料有變動" in flat(sent[-1]) and calls == []


def test_partial_failure_is_not_reported_complete(sent, db, monkeypatch):
    """PRIV-09：逐項回報真實狀態，不假稱全部完成。"""
    monkeypatch.setattr(main, "_delete_my_data", lambda uid: {"sheets_error": True})
    monkeypatch.setattr(main, "sheets_exporter", object())
    token = review_token(sent)
    run(pb(f"act=privacy_delete_confirm&cid={token}"))
    text = flat(sent[-1])
    assert "部分完成" in text and "失敗" in text and "已完成" not in text


def test_clear_temp_keeps_saved_data(sent, db, monkeypatch):
    """PRIV-04：清除本次健診暫存，不動已建檔資料與其他功能暫存。"""
    deleted = []
    monkeypatch.setattr(main, "_delete_my_data", lambda uid: deleted.append(uid))
    run(pb("act=checkup_quick"))
    main.plain_reply.details.save("UQ1", "checkup", "保單健診", reason="r")
    main.plain_reply.details.save("UQ1", "education", "教育", reason="e")
    run(pb("act=privacy_clear_temp"))
    assert qc.store.get("UQ1") is None
    assert main.plain_reply.details.get("UQ1", "checkup") is None
    assert main.plain_reply.details.get("UQ1", "education") is not None
    assert deleted == [] and "沒有變動" in flat(sent[-1])


def test_checkup_reports_scope_reports_not_stored(sent, db):
    token = review_token(sent, scope="checkup_reports")
    run(pb(f"act=privacy_delete_confirm&cid={token}"))
    text = flat(sent[-1])
    assert "已完成" in text and "本來就沒有儲存" in text


def test_cancel_only_before_confirm(sent, db, monkeypatch):
    monkeypatch.setattr(main, "_delete_my_data", lambda uid: {})
    token = review_token(sent)
    run(pb(f"act=privacy_delete_confirm&cid={token}"))
    run(pb(f"act=privacy_delete_cancel&cid={token}"))
    assert "已經執行" in flat(sent[-1])


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_concurrent_confirm_runs_once(tmp_path, backend):
    """PRIV-07/RT-05：同一確認碼並行確認只執行一次。"""
    if backend == "memory":
        store = pdel.MemoryDeletionStore()
    else:
        d = dbmod.Database(f"sqlite:///{tmp_path / 'del.db'}")
        d.init()
        store = pdel.SqlDeletionStore(d)
    calls = []
    lock = threading.Lock()

    def executor(scope, user):
        with lock:
            calls.append(user)
        return {"database": "done"}

    svc = pdel.PrivacyDeletionService(lambda: store, executor,
                                      lambda scope, user: "1")
    token, _job = svc.review("U1", "all_saved_personal_data")
    outcomes = []
    threads = [threading.Thread(target=lambda: outcomes.append(
        svc.confirm("U1", token)[0])) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == ["U1"]
    assert outcomes.count("completed") == 1
    assert set(outcomes) <= {"completed", "already"}


def test_overall_status():
    assert pdel.overall_status({"a": "done", "b": "not_stored"}) == pdel.COMPLETED
    assert pdel.overall_status({"a": "done", "b": "failed"}) == pdel.PARTIAL
    assert pdel.overall_status({"a": "failed"}) == pdel.FAILED


# ---------------------------------------------------------------- webhook 重試
def test_failed_event_can_be_retried_on_redelivery(sent, monkeypatch):
    """§6.1-4：處理失敗不標記完成，LINE 重送同一 webhookEventId 可重試。"""
    attempts = []

    def flaky(api, event):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("boom")

    class DummyClient:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(main, "handle_postback", flaky)
    monkeypatch.setattr(main, "ApiClient", lambda conf: DummyClient())
    monkeypatch.setattr(main, "MessagingApi", lambda c: SimpleNamespace())
    monkeypatch.setattr(main, "MessagingApiBlob", lambda c: SimpleNamespace())
    event = pb("act=menu_advisor", eid="retry-1")
    main.process_events([event])
    main.process_events([event])  # 失敗後重送：可重試
    main.process_events([event])  # 已成功：再重送不重複處理
    assert len(attempts) == 2
