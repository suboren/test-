"""優化功能：Sheets 同步、顧問推薦碼、R02 開場白、Flex 通知、redelivery 去重。"""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage, TextMessage
from linebot.v3.webhooks import MessageEvent, TextMessageContent, UserSource

import app.db as dbmod
import app.main as main
import app.notifications as notifications
from app.policy_sync import (
    expiry_date, next_billing_date, parse_amount, parse_date, parse_freq,
    sync_policy_rows,
)

TODAY = date(2026, 12, 15)


def make_db():
    d = dbmod.Database("sqlite://")
    d.init()
    return d


def sheet_row(**kw):
    row = {
        "建檔時間": "2026-12-15 10:40:00", "LINE User ID": "U1",
        "保險公司": "新光人壽", "保單號碼": "******1234", "生效日期": "2020-12-22",
        "繳別": "年繳", "總保費": "116,308元", "險種名稱": "住院醫療終身保險",
        "主/附約": "主約", "保額/計畫別": "100萬元", "繳費年期": "20年",
        "單項保費": "30,000元", "辨識備註": "保單總覽匯入；正常繳費件",
    }
    row.update(kw)
    return row


# ---------------------------------------------------------------- 解析
def test_parse_amount_currency():
    assert parse_amount("美元2,317元") == (2317.0, "USD")
    assert parse_amount("116,308元") == (116308.0, "TWD")
    assert parse_amount("澳幣1,200元") == (1200.0, "AUD")
    assert parse_amount("30萬元") == (300000.0, "TWD")
    assert parse_amount("") == (None, "TWD")


def test_parse_date_roc_and_freq():
    assert parse_date("115/12/14") == date(2026, 12, 14)
    assert parse_date("2020-12-22") == date(2020, 12, 22)
    assert parse_freq("半年繳") == ("semi_annual", 2, 6)
    assert parse_freq("月繳") == ("monthly", 12, 1)
    assert parse_freq("躉繳")[1] == 0


def test_next_billing_and_expiry():
    eff = date(2020, 12, 22)
    assert next_billing_date(eff, 12, TODAY) == date(2026, 12, 22)
    assert next_billing_date(eff, 1, TODAY) == date(2026, 12, 22)
    assert next_billing_date(date(2020, 1, 31), 1, date(2026, 2, 1)) == date(2026, 2, 28)
    assert next_billing_date(eff, 0, TODAY) is None  # 躉繳
    assert expiry_date(eff, "20年") == date(2040, 12, 22)
    assert expiry_date(eff, "終身") is None


# ---------------------------------------------------------------- Sheets 同步
def test_sync_creates_then_updates_without_duplicates():
    d = make_db()
    rows = [sheet_row(),
            sheet_row(險種名稱="防癌終身健康保險", 單項保費="美元2,317元", 繳別="半年繳")]
    r1 = sync_policy_rows(d, rows, today=TODAY)
    assert r1 == {"created": 2, "updated": 0, "skipped": 0}
    r2 = sync_policy_rows(d, rows, today=TODAY)
    assert r2 == {"created": 0, "updated": 2, "skipped": 0}
    with d.Session() as s:
        policies = s.query(dbmod.Policy).all()
        assert len(policies) == 2
        med = next(p for p in policies if "住院" in p.product_name)
        assert med.annual_premium == 30000.0
        assert med.next_billing_date == date(2026, 12, 22)
        assert med.expiry_date == date(2040, 12, 22)
        assert med.product_category == "medical"
        cancer = next(p for p in policies if "防癌" in p.product_name)
        assert cancer.annual_premium == 2317.0 * 2  # 半年繳換算年繳
        assert cancer.coverage_summary_json["currency"] == "USD"
        assert cancer.product_category == "cancer"
        user = s.query(dbmod.User).filter_by(line_user_id="U1").one()
        assert user.binding_status == "policy_linked"


def test_sync_paid_up_no_billing_and_r05_fires():
    d = make_db()
    rows = [sheet_row(辨識備註="保單總覽匯入；繳費期滿"),
            sheet_row(保單號碼="******9999", 險種名稱="意外傷害保險",
                      生效日期="2021-12-22")]
    sync_policy_rows(d, rows, today=TODAY)
    with d.Session() as s:
        paid = s.query(dbmod.Policy).filter_by(policy_number_masked="******1234").one()
        assert paid.next_billing_date is None
    # 12/22 繳費、今天 12/15 → 剛好 7 天前，R05 應觸發且帶 Flex
    actions = d.evaluate_cron_rules(today=TODAY)
    r05 = [a for a in actions if (a.get("flex") or {}).get("kind") == "r05_billing"]
    assert len(r05) == 1 and r05[0]["flex"]["due_date"] == "2026-12-22"


def test_sync_skips_incomplete_and_disabled_db():
    d = make_db()
    assert sync_policy_rows(d, [sheet_row(**{"LINE User ID": ""})])["skipped"] == 1
    assert sync_policy_rows(dbmod.Database(""), [sheet_row()]) == {
        "created": 0, "updated": 0, "skipped": 0}


# ---------------------------------------------------------------- 顧問/推薦碼
def test_register_agent_unique_code_and_bind():
    d = make_db()
    info = d.register_agent("A1", "小明")
    assert info["created"] and len(info["referral_code"]) == 6
    again = d.register_agent("A1")
    assert not again["created"] and again["referral_code"] == info["referral_code"]

    result = d.bind_referral("U1", info["referral_code"].lower())
    assert result["status"] == "bound"
    assert result["actions"][0]["to"] == "A1"
    assert d.bind_referral("U1", info["referral_code"])["status"] == "already_bound"
    assert d.bind_referral("A1", info["referral_code"])["status"] == "self"
    assert d.bind_referral("U2", "ZZZZZZ")["status"] == "invalid_code"
    assert d.get_agent("A1")["client_count"] == 1
    with d.Session() as s:
        user = s.query(dbmod.User).filter_by(line_user_id="U1").one()
        tags = s.query(dbmod.UserTag).filter_by(user_id=user.id).count()
        assert tags == 1  # source_referral


def test_agent_disabled_db_graceful():
    d = dbmod.Database("")
    assert d.register_agent("A1") is None
    assert d.get_agent("A1") is None
    assert d.bind_referral("U1", "ABC123")["status"] == "db_disabled"
    assert d.user_policy_summary("U1") == ""


# ---------------------------------------------------------------- Flex / 開場白
def test_flex_cards_build():
    cards = [
        notifications.build_agent_alert_card("🔥 高意願", "內容", "開場白", "缺口"),
        notifications.build_travel_card(),
        notifications.build_billing_reminder_card("新光人壽", "醫療險", "保費繳納", "2026-12-22"),
        notifications.build_reactivation_card(),
    ]
    assert all(isinstance(c, FlexMessage) for c in cards)
    assert notifications.build_flex_for_action({"flex": {"kind": "r04_travel"}}) is not None
    assert notifications.build_flex_for_action({"text": "hi"}) is None


def test_icebreaker_fallback_without_gemini(monkeypatch):
    monkeypatch.setattr(notifications.config, "GEMINI_API_KEY", "")
    ice, gap = notifications.generate_icebreaker("ocr_uploaded", 65, "")
    assert ice and gap


def test_icebreaker_ai_failure_falls_back(monkeypatch):
    monkeypatch.setattr(notifications.config, "GEMINI_API_KEY", "x")
    monkeypatch.setattr(notifications.config, "generate_content",
                        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("503")))
    ice, gap = notifications.generate_icebreaker("calc_completed", 60, "摘要")
    assert ice and gap


# ---------------------------------------------------------------- main 整合
@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    return out


_seq = [1000]


def text_event(text, user="U1"):
    _seq[0] += 1
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=f"opt{_seq[0]}",
        reply_token="t", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text, quote_token="q"))


def run(event):
    main._dispatch(SimpleNamespace(), SimpleNamespace(), event)


def test_agent_commands_flow(sent, monkeypatch):
    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    pushed = []
    monkeypatch.setattr(main, "_run_flywheel_actions", lambda a, **kw: pushed.extend(a))
    run(text_event("顧問註冊 小明", user="A1"))
    assert "推薦碼" in sent[-1][0].text and "line.me" in sent[-1][0].text
    code = d.get_agent("A1")["referral_code"]
    run(text_event("我的推薦碼", user="A1"))
    assert code in sent[-1][0].text
    run(text_event("顧問清單", user="A1"))
    assert "綁定客戶：0" in sent[-1][0].text
    run(text_event(f"推薦碼 {code}", user="U9"))
    assert "已綁定專屬顧問" in sent[-1][0].text
    assert pushed and pushed[0]["to"] == "A1"
    run(text_event("推薦碼 NOPE99", user="U8"))
    assert "找不到這個推薦碼" in sent[-1][0].text


def test_commands_graceful_without_db(sent, monkeypatch):
    monkeypatch.setattr(main, "flywheel_db", dbmod.Database(""))
    for cmd in ("顧問註冊", "我的推薦碼", "顧問清單", "同步保單", "推薦碼 ABC123"):
        run(text_event(cmd))
        assert "尚未啟用" in sent[-1][0].text, cmd


def test_sync_command_reports_counts(sent, monkeypatch):
    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    monkeypatch.setattr(main, "sheets_exporter",
                        SimpleNamespace(fetch_all_records=lambda: [sheet_row()]))
    run(text_event("同步保單"))
    assert "新增 1 筆" in sent[-1][0].text


def test_redelivery_does_not_double_log_flywheel(sent, monkeypatch):
    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    monkeypatch.setattr(main, "_run_flywheel_actions", lambda a, **kw: None)
    event = text_event("選單")
    run(event)
    run(event)  # redelivery：相同 webhook_event_id
    with d.Session() as s:
        assert s.query(dbmod.InteractionEvent).count() == 1


def test_flywheel_push_flex_then_text_fallback(monkeypatch):
    calls = []

    class FakeApi:
        def __init__(self, client):
            pass

        def push_message(self, req):
            calls.append(req.messages[0])
            if isinstance(req.messages[0], FlexMessage):
                raise RuntimeError("flex rejected")

    monkeypatch.setattr(main, "MessagingApi", FakeApi)
    class FakeClient:
        def __init__(self, cfg):
            pass

        def __enter__(self):
            return None

        def __exit__(self, *a):
            return None

    monkeypatch.setattr(main, "ApiClient", FakeClient)
    main._run_flywheel_actions([{"type": "send_user", "to": "U1",
                                 "flex": {"kind": "r07_reactivation"}, "text": "純文字備援"}])
    assert isinstance(calls[0], FlexMessage)
    assert isinstance(calls[1], TextMessage) and calls[1].text == "純文字備援"


def test_r02_push_enriches_icebreaker(monkeypatch):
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
    monkeypatch.setattr(main.notifications, "generate_icebreaker",
                        lambda et, score, summary: ("AI開場白", "AI缺口"))
    monkeypatch.setattr(main, "sheets_exporter", None)
    action = {"type": "notify_agent", "to": "A1", "text": "高意願",
              "flex": {"kind": "r02_agent_alert"}, "event_type": "ocr_uploaded",
              "lead_score": 65, "user_line_id": "U1"}
    main._run_flywheel_actions([action])
    assert action["icebreaker"] == "AI開場白"
    assert isinstance(pushed[0].messages[0], FlexMessage)


def test_cron_syncs_before_rules(monkeypatch):
    import asyncio

    d = make_db()
    monkeypatch.setattr(main, "flywheel_db", d)
    monkeypatch.setattr(main.config, "CRON_TOKEN", "tok")
    monkeypatch.setattr(main, "sheets_exporter",
                        SimpleNamespace(fetch_all_records=lambda: [sheet_row()]))
    pushed = []
    monkeypatch.setattr(main, "_run_flywheel_actions", lambda a, **kw: pushed.extend(a))
    # 生效 12/22 年繳 → 同步後 next_billing 12/22；以真實 today 跑只驗證同步有發生
    result = asyncio.run(main.cron_automation(x_cron_token="tok"))
    assert result["synced"]["created"] == 1
    with d.Session() as s:
        assert s.query(dbmod.Policy).count() == 1
