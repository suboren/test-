"""營運/合規：隱私同意攔截、刪除我的資料、顧問白名單/邀請碼、
推播額度優先序、健診 DB 優先讀取、條款版本指令。"""
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage, TextMessage
from linebot.v3.webhooks import (
    FollowEvent, ImageMessageContent, MessageEvent, PostbackContent,
    PostbackEvent, TextMessageContent, UserSource,
)

import app.db as dbmod
import app.main as main
from app.policy_analytics import summarize_user_policies
from app.policy_sync import rows_from_db_policies, sync_policy_rows
from app.sheets_exporter import PolicySheetsExporter

_seq = [5000]


def _eid():
    _seq[0] += 1
    return f"cmp{_seq[0]}"


def make_db():
    d = dbmod.Database("sqlite://")
    d.init()
    return d


def text_event(text, user):
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text, quote_token="q"))


def postback_event(data, user):
    return PostbackEvent(
        type="postback", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data))


def run(event):
    main._dispatch(SimpleNamespace(),
                   SimpleNamespace(get_message_content=lambda message_id: b"img"),
                   event)


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main._invalidate_checkup_cache()
    return out


def sheet_row(user="DBU1", **kw):
    row = {
        "建檔時間": "2026-12-15 10:40:00", "LINE User ID": user,
        "保險公司": "新光人壽", "保單號碼": "******1234", "生效日期": "2020-12-22",
        "繳別": "年繳", "總保費": "", "險種名稱": "住院醫療終身保險",
        "主/附約": "主約", "保額/計畫別": "100萬元", "繳費年期": "20年",
        "單項保費": "30,000元", "辨識備註": "",
    }
    row.update(kw)
    return row


# ---------------------------------------------------------------- 隱私同意
def test_follow_sends_privacy_card(sent, monkeypatch):
    monkeypatch.setattr(main, "flywheel_db", make_db())
    ev = FollowEvent(
        type="follow", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id="NEW1"),
        follow={"isUnblocked": False})
    run(ev)
    flexes = [m for m in sent[0] if isinstance(m, FlexMessage)]
    assert len(flexes) >= 2  # 隱私卡 + 主選單
    assert "隱私告知" in str(flexes[0].to_dict())


def test_consent_gate_blocks_personal_features(sent, monkeypatch):
    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    monkeypatch.setattr(main, "sheets_exporter", None)
    for cmd in ("保單健診", "理賠預審", "找顧問"):
        run(text_event(cmd, user="NEW2"))
        assert "隱私告知" in sent[-1][0].text, cmd
        assert isinstance(sent[-1][1], FlexMessage)
    # 照片建檔同樣攔截，且不呼叫辨識
    called = []
    monkeypatch.setattr(main, "parse_policy_image",
                        lambda b: called.append(b))
    img = MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id="NEW2"),
        message=ImageMessageContent(type="image", id="9",
                                    content_provider={"type": "line"},
                                    quote_token="q"))
    run(img)
    assert "隱私告知" in sent[-1][0].text and called == []
    # 推薦碼綁定攔截
    info = d.register_agent("AGT9", "顧問")
    run(text_event(f"推薦碼 {info['referral_code']}", user="NEW2"))
    assert "隱私告知" in sent[-1][0].text
    # 未同意前飛輪不記錄事件、不建用戶列
    with d.Session() as s:
        assert s.query(dbmod.User).filter_by(line_user_id="NEW2").count() == 0
        assert s.query(dbmod.InteractionEvent).count() == 0


def test_terms_query_allowed_without_consent(sent, monkeypatch):
    monkeypatch.setattr(main, "flywheel_db", make_db())
    run(text_event("條款查詢", user="NEW3"))
    assert isinstance(sent[-1][-1], FlexMessage)  # 保單選擇器，不被攔截
    run(text_event("條款版本", user="NEW3"))
    assert "條款版本" in sent[-1][0].text


def test_consent_then_features_unlocked(sent, monkeypatch):
    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    monkeypatch.setattr(main, "sheets_exporter", None)
    run(postback_event("action=privacy_consent", user="NEW4"))
    assert "感謝您的同意" in sent[-1][0].text
    assert d.has_consent("NEW4")
    with d.Session() as s:  # 同意後補記 follow 事件
        assert s.query(dbmod.InteractionEvent).count() == 1
    run(text_event("保單健診", user="NEW4"))
    assert "找不到您的保單建檔紀錄" in sent[-1][0].text  # 已放行（DB 無資料）
    run(text_event("隱私權", user="NEW4"))
    assert "已同意" in str(sent[-1][0].to_dict())


# ---------------------------------------------------------------- 刪除我的資料
def test_delete_my_data_flow(sent, monkeypatch):
    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    info = d.register_agent("DEL1", "顧問甲")
    d.record_consent("DEL1", "2026-12-16")
    with main._consent_lock:
        main._consent_memory.add("DEL1")
    d.bind_referral("CLI1", info["referral_code"])
    d.log_event("DEL1", "preclaim_queried", payload={"scenario": "住院"})
    sync_policy_rows(d, [sheet_row(user="DEL1")])
    deleted = {}
    monkeypatch.setattr(main, "sheets_exporter", SimpleNamespace(
        delete_user_rows=lambda uid: deleted.update(uid=uid) or
        {"policy_rows": 3, "contact_rows": 1}))

    # V2.1：文字只開啟個資管理頁，不直接刪除
    run(text_event("刪除我的資料", user="DEL1"))
    assert isinstance(sent[-1][0], FlexMessage)
    assert "個資管理" in str(sent[-1][0].to_dict())
    # 舊「確定刪除」卡也只開啟個資管理，不可一鍵刪除
    run(postback_event("action=delete_my_data_confirm", user="DEL1"))
    assert "個資管理" in str(sent[-1][0].to_dict())
    assert d.get_agent("DEL1") is not None and deleted == {}
    # 選全部刪除：影響卡含顧問身分警告與單次確認碼
    run(postback_event("act=privacy_delete_review&scope=all_saved_personal_data",
                       user="DEL1"))
    card = str(sent[-1][0].to_dict())
    assert "顧問身分" in card and "確認刪除（無法復原）" in card
    cid = re.search(r"act=privacy_delete_confirm&cid=([A-Za-z0-9_-]+)", card).group(1)
    # 取消保留
    run(postback_event(f"act=privacy_delete_cancel&cid={cid}", user="DEL1"))
    assert "沒有刪除任何資料" in sent[-1][0].text
    assert d.get_agent("DEL1") is not None
    # 已取消的確認碼不能再用
    run(postback_event(f"act=privacy_delete_confirm&cid={cid}", user="DEL1"))
    assert "不會重複刪除" in sent[-1][0].text or "失效" in sent[-1][0].text
    assert d.get_agent("DEL1") is not None
    # 舊卡的取消按鈕仍可用
    run(postback_event("action=delete_my_data_cancel", user="DEL1"))
    assert "完整保留" in sent[-1][0].text
    # 重新確認後刪除
    run(postback_event("act=privacy_delete_review&scope=all_saved_personal_data",
                       user="DEL1"))
    cid = re.search(r"act=privacy_delete_confirm&cid=([A-Za-z0-9_-]+)",
                    str(sent[-1][0].to_dict())).group(1)
    run(postback_event(f"act=privacy_delete_confirm&cid={cid}", user="DEL1"))
    reply = sent[-1][0].text
    assert "已完成" in reply and "資料庫" in reply and "試算表" in reply
    # 重複點擊不重複刪除
    run(postback_event(f"act=privacy_delete_confirm&cid={cid}", user="DEL1"))
    assert "不會重複刪除" in sent[-1][0].text
    assert deleted["uid"] == "DEL1"
    assert d.get_agent("DEL1") is None
    assert not d.has_consent("DEL1")
    assert "DEL1" not in main._consent_memory
    with d.Session() as s:
        assert s.query(dbmod.User).filter_by(line_user_id="DEL1").count() == 0
        assert s.query(dbmod.Policy).count() == 0
        assert s.query(dbmod.InteractionEvent).filter(
            dbmod.InteractionEvent.event_type == "preclaim_queried").count() == 0
        client = s.query(dbmod.User).filter_by(line_user_id="CLI1").one()
        assert client.assigned_agent_id is None  # 客戶解綁但資料保留


def test_sheets_delete_user_rows_unit():
    exporter = PolicySheetsExporter.__new__(PolicySheetsExporter)
    exporter.worksheet_name = "保單明細"
    exporter.contact_worksheet_name = "諮詢需求"

    class FakeWS:
        def __init__(self, values):
            self.values = values
            self.deleted = []

        def get_all_values(self):
            return [list(r) for r in self.values]

        def delete_rows(self, start, end):
            self.deleted.append((start, end))
            del self.values[start - 1:end]

    policy_ws = FakeWS([
        ["建檔時間", "LINE User ID"],
        ["t", "DEL9"], ["t", "OTHER"], ["t", "DEL9"], ["t", "DEL9"],
    ])
    contact_ws = FakeWS([["登記時間", "LINE User ID"], ["t", "DEL9"]])
    exporter._get_worksheet = lambda title, headers: (
        policy_ws if title == "保單明細" else contact_ws)
    result = exporter.delete_user_rows("DEL9")
    assert result == {"policy_rows": 3, "contact_rows": 1}
    assert policy_ws.values == [["建檔時間", "LINE User ID"], ["t", "OTHER"]]


# ---------------------------------------------------------------- 顧問白名單
def test_agent_whitelist_env(sent, monkeypatch):
    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    monkeypatch.setenv("AGENT_WHITELIST", "UADMIN,SHAREDCODE")
    # 不在名單、無邀請碼 → 拒絕
    run(text_event("顧問註冊 阿華", user="AGNEW1"))
    assert "邀請制" in sent[-1][0].text
    assert d.get_agent("AGNEW1") is None
    # 共用邀請碼 → 通過
    run(text_event("顧問註冊 阿華 SHAREDCODE", user="AGNEW1"))
    assert "推薦碼" in sent[-1][0].text
    # user id 在名單 → 通過
    assert d.register_agent("UADMIN", "管理員")["created"]
    # 現有顧問更新不受白名單影響
    assert not d.register_agent("AGNEW1", "阿華2")["created"]


def test_agent_invite_one_time(sent, monkeypatch):
    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    monkeypatch.delenv("AGENT_WHITELIST", raising=False)
    d.register_agent("AGT1", "資深顧問")
    # 非顧問不能產生邀請碼
    run(text_event("產生邀請碼", user="AGNEW2"))
    assert "僅現有顧問" in sent[-1][0].text
    # 顧問產生一次性邀請碼
    run(text_event("產生邀請碼", user="AGT1"))
    code = re.search(r"INV-[A-Z0-9]+", sent[-1][0].text).group(0)
    # 啟用白名單後，新顧問憑邀請碼註冊
    monkeypatch.setenv("AGENT_WHITELIST", "UADMIN")
    run(text_event(f"顧問註冊 新人 {code}", user="AGNEW2"))
    assert "推薦碼" in sent[-1][0].text
    # 同一邀請碼不可重用
    run(text_event(f"顧問註冊 另一人 {code}", user="AGNEW3"))
    assert "邀請制" in sent[-1][0].text
    # 過期邀請碼失效
    invite = d.create_agent_invite("AGT1")
    with d.Session() as s:
        row = s.query(dbmod.AgentInvite).filter_by(code=invite["code"]).one()
        row.expires_at = row.expires_at - timedelta(days=30)
        s.commit()
    assert d.register_agent("AGNEW4", "新人", invite_code=invite["code"]) == \
        {"status": "not_whitelisted"}


def test_agent_open_registration_without_whitelist(monkeypatch):
    monkeypatch.delenv("AGENT_WHITELIST", raising=False)
    d = make_db()
    assert d.register_agent("AGOPEN", "開放")["created"]


# ---------------------------------------------------------------- 推播額度
def test_push_quota_priority_db():
    d = make_db()
    for _ in range(8):  # limit=10，低優先可用到 80%
        assert d.try_reserve_push("low", "r07_reactivation", "U", limit=10)
    assert not d.try_reserve_push("low", "r07_reactivation", "U", limit=10)
    assert d.try_reserve_push("high", "r05_billing", "U", limit=10)
    assert d.try_reserve_push("high", "r02_agent_alert", "A", limit=10)
    assert not d.try_reserve_push("high", "r05_billing", "U", limit=10)
    usage = d.push_usage()
    assert usage["total"] == 10 and usage["high"] == 2 and usage["low"] == 8


def test_push_quota_blocks_low_priority_actions(sent, monkeypatch):
    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    monkeypatch.setattr(main.config, "PUSH_MONTHLY_LIMIT", 10)
    for _ in range(8):
        d.record_push("high", "r05_billing", "U")
    pushed = []

    class FakeApi:
        def __init__(self, client):
            pass

        def push_message(self, req):
            pushed.append(req)

    class FakeClient:
        def __init__(self, cfg):
            pass

        def __enter__(self):
            return None

        def __exit__(self, *a):
            return None

    monkeypatch.setattr(main, "MessagingApi", FakeApi)
    monkeypatch.setattr(main, "ApiClient", FakeClient)
    # 低優先喚醒被擋
    main._run_flywheel_actions([{"type": "send_user", "to": "U9x",
                                 "flex": {"kind": "r07_reactivation"},
                                 "text": "喚醒"}])
    assert pushed == []
    # 高優先繳費提醒照送
    main._run_flywheel_actions([{"type": "send_user", "to": "U9x",
                                 "flex": {"kind": "r05_billing", "insurer": "新光",
                                          "product": "醫療險", "what": "保費繳納",
                                          "due_date": "2026-12-22"},
                                 "text": "提醒"}])
    assert len(pushed) == 1


def test_quota_command_agent_only(sent, monkeypatch):
    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    d.register_agent("AGT2", "顧問")
    d.record_push("high", "r05_billing", "U")
    run(text_event("額度", user="NEW5"))
    assert "僅供顧問" in sent[-1][0].text
    run(text_event("額度", user="AGT2"))
    assert "已用：1 / 200" in sent[-1][0].text


# ---------------------------------------------------------------- DB 優先健診
def test_db_first_summary_same_basis_as_sheets():
    rows = [
        sheet_row(),
        sheet_row(**{"險種名稱": "防癌終身保險", "保額/計畫別": "180萬元",
                     "單項保費": "12,000元"}),
        sheet_row(**{"保險公司": "富邦人壽", "保單號碼": "******9999",
                     "繳別": "月繳", "險種名稱": "意外傷害保險",
                     "保額/計畫別": "50萬元", "單項保費": "1,000元"}),
    ]
    sheets_summary = summarize_user_policies(rows, target_user_id="DBU1")
    d = make_db()
    sync_policy_rows(d, rows)
    db_rows = rows_from_db_policies(d.user_policies("DBU1"), "DBU1")
    db_summary = summarize_user_policies(db_rows, target_user_id="DBU1")
    assert db_summary.policy_count == sheets_summary.policy_count == 2
    assert db_summary.matched_rows == sheets_summary.matched_rows == 3
    assert db_summary.estimated_annual_premium == \
        sheets_summary.estimated_annual_premium == 30000 + 12000 + 1000 * 12
    for cat, bucket in sheets_summary.coverage_by_category.items():
        assert db_summary.coverage_by_category[cat]["numeric_sum"] == \
            bucket["numeric_sum"], cat


def test_load_checkup_summary_db_first_then_sheets_fallback(sent, monkeypatch):
    d = make_db()
    sync_policy_rows(d, [sheet_row(user="DBU2")])
    monkeypatch.setattr(main, "flywheel_db", d)

    def boom():
        raise AssertionError("DB 有資料時不應讀 Sheets")

    monkeypatch.setattr(main, "sheets_exporter",
                        SimpleNamespace(fetch_all_records=boom))
    summary, error = main._load_checkup_summary("DBU2")
    assert error is None and summary.matched_rows == 1

    # DB 無資料 → fallback Sheets
    main._invalidate_checkup_cache()
    monkeypatch.setattr(main, "sheets_exporter", SimpleNamespace(
        fetch_all_records=lambda: [sheet_row(user="DBU3")]))
    summary, error = main._load_checkup_summary("DBU3")
    assert error is None and summary.matched_rows == 1


# ---------------------------------------------------------------- 條款版本
def test_terms_version_command(sent, monkeypatch):
    monkeypatch.setattr(main, "flywheel_db", make_db())
    run(text_event("條款版本", user="NEW6"))
    text = sent[-1][0].text
    assert "國泰人壽" in text and "富邦人壽" in text and "新光人壽" in text
    assert "2026-12-15" in text  # 國泰/富邦 crawler 抓取日期
    assert "未記錄" in text  # 新光官方來源被擋，誠實標示
