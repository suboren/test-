"""Lin 2026-12-17 兩問題：
1. 健診資料辨識是哪位好友的（userId 隔離 + 顯示名稱）。
2. 「住院日額」等非主選單問題針對問題直答，不跳條款商品選單；
   明確條款問題才進條款流程；模糊問題先確認意圖。
測試只用合成數字。
"""
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage
from linebot.v3.webhooks import (
    GroupSource,
    MessageEvent,
    PostbackContent,
    PostbackEvent,
    TextMessageContent,
    UserSource,
)

import app.db as dbmod
import app.main as main
from app import personal_query
from app.benefit_summary import BenefitItem, BenefitSummary
from app.checkup_chart import build_checkup_chart_bubble
from app.policy_analytics import (
    UserPolicySummary,
    format_user_summary_text,
    summarize_user_policies,
)
from app.policy_sync import sync_policy_rows
from app.sheets_exporter import CONTACT_HEADERS, HEADERS, PolicySheetsExporter


def make_bs(user="U1", daily=3000):
    return BenefitSummary(user_id=user, source="manual", items=[
        BenefitItem("住院日額", "疾病住院日額合計", daily, daily + 2000, "daily"),
        BenefitItem("住院日額", "意外住院日額合計", daily + 1000,
                    daily + 3000, "daily"),
        BenefitItem("醫療實支", "醫療實支雜費限額", 200_000),
        BenefitItem("身故保障", "一般身故", 5_000_000),
        BenefitItem("癌症保障", "癌症初次重度", 1_000_000),
    ], annual_premium_twd=120_000, policy_count=3)


def summary_with_bs(user="U1", daily=3000):
    s = UserPolicySummary(user_id=user, matched_rows=3, policy_count=3,
                          estimated_annual_premium=120_000)
    s.benefit_summary = make_bs(user, daily)
    return s


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(main.registry, "get_policy_file", lambda pid: None)
    monkeypatch.setattr(main.registry, "_llm_route", lambda q, c: None)
    monkeypatch.setattr(
        main, "ask_insurance_question_with_history",
        lambda **kw: f"回答：{kw['question']}")
    main.memory_manager.clear("U1")
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main.registry._user_active_policy.clear()
    main._pending_clarify.clear()
    main._profile_cache.clear()
    main._invalidate_checkup_cache()
    main.preclaim.sessions.clear("U1")
    main.pending_contacts.discard("U1")
    return out


_seq = [5000]


def _eid():
    _seq[0] += 1
    return f"pq{_seq[0]}"


def text_event(text, user="U1"):
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text,
                                   quote_token="q"))


def postback_event(data, user="U1"):
    return PostbackEvent(
        type="postback", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data))


def run(event, api=None):
    main._dispatch(api or SimpleNamespace(),
                   SimpleNamespace(get_message_content=lambda message_id: b"img"),
                   event)


def all_text(msgs):
    parts = []
    for m in msgs:
        parts.append(getattr(m, "text", "") or getattr(m, "alt_text", ""))
        contents = getattr(m, "contents", None)
        if contents is not None:
            parts.append(str(contents.to_dict()))
    return "\n".join(parts)


# ---------------------------------------------------------------- 分類
def test_classify_personal_keywords():
    cases = {
        "住院日額": "daily",
        "我的住院日額多少": "daily",
        "實支實付": "real_expense",
        "癌症給付多少": "cancer",
        "身故保障": "death",
        "我的保額": "overview",
        "我有多少保障": "overview",
        "查我的保障": "overview",
        "意外身故多少": "accident",
        "年繳保費多少": "premium",
    }
    for text, code in cases.items():
        q = personal_query.classify_personal_query(text)
        assert q is not None and q.code == code, text


def test_classify_claim_estimate_not_personal():
    # 理賠試算走理賠協助，不攔截成個人保障直答
    assert personal_query.classify_personal_query(
        "住院手術可以賠多少？自費約6萬，住2天") is None
    assert personal_query.classify_personal_query("等待期幾天") is None
    assert personal_query.classify_personal_query("保險怎麼買") is None


# ---------------------------------------------------------------- 問題二路由
def test_daily_allowance_answers_from_filed_data(sent, monkeypatch):
    """截圖重現：打「住院日額」直接回答建檔金額，不跳條款商品選單。"""
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (summary_with_bs(uid), None))
    run(text_event("住院日額"))
    reply = all_text(sent[0])
    assert "3,000" in reply and "5,000" in reply  # 疾病住院日額合計區間
    assert "保障彙總" in reply  # 來源標示
    assert "請選擇要查詢的保單商品" not in reply
    assert "查詢依據" not in reply
    assert isinstance(sent[0][0], FlexMessage)  # 圖示卡先


def test_daily_allowance_no_data_guides_filing(sent, monkeypatch):
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (UserPolicySummary(user_id=uid), None))
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda uid: [])
    run(text_event("住院日額"))
    reply = all_text(sent[0])
    assert "查不到" in reply and "截圖" in reply and "保單健診" in reply
    assert "請選擇要查詢的保單商品" not in reply


def test_personal_fallback_policy_rows(sent, monkeypatch):
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (UserPolicySummary(user_id=uid), None))
    rows = [{"LINE User ID": "U1", "保險公司": "測試人壽",
             "保單號碼": "******1234", "險種名稱": "住院日額醫療附約",
             "主/附約": "附約", "保額/計畫別": "2,000元/日"}]
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda uid: rows)
    run(text_event("住院日額"))
    reply = all_text(sent[0])
    assert "2,000" in reply and "保額口徑" in reply
    assert "請選擇要查詢的保單商品" not in reply


def test_explicit_terms_question_still_terms_flow(sent):
    run(text_event("國泰真康順手術醫療終身保險（外溢型）的等待期幾天？"))
    assert sent[0][0].text.startswith("📌 查詢依據：【國泰人壽")


def test_terms_keyword_goes_to_selector(sent):
    # 明確說「條款」但沒指明商品 → 商品選擇（這是正確的條款流程）
    run(text_event("條款裡等待期怎麼寫？"))
    assert "請選擇要查詢的保單商品" in all_text(sent[0])


def test_locked_policy_terms_vocab_still_terms(sent):
    run(postback_event("action=select_policy&policy_id=cathay_med_2025"))
    run(text_event("等待期幾天？"))
    assert sent[1][0].text.startswith("📌 查詢依據：【國泰人壽")


def test_ambiguous_question_asks_intent(sent):
    run(text_event("保險怎麼買比較好"))
    reply = all_text(sent[0])
    assert "查我的保障" in reply and "查商品條款" in reply and "找顧問" in reply
    assert "請選擇要查詢的保單商品" not in reply
    assert "查詢依據" not in reply


def test_waiting_period_without_lock_asks_intent(sent):
    run(text_event("等待期幾天？"))
    reply = all_text(sent[0])
    assert "查我的保障" in reply and "查商品條款" in reply
    assert "請選擇要查詢的保單商品" not in reply


def test_clarify_personal_intent_shows_overview(sent, monkeypatch):
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (summary_with_bs(uid), None))
    run(text_event("保險怎麼買比較好"))
    run(postback_event("action=clarify_intent&intent=personal"))
    reply = all_text(sent[1])
    assert "500" in reply  # 一般身故 500 萬
    assert "請選擇要查詢的保單商品" not in reply


def test_clarify_terms_intent_then_select_auto_answers(sent):
    run(text_event("等待期幾天？"))
    run(postback_event("action=clarify_intent&intent=terms"))
    assert "請選擇要查詢的保單商品" in all_text(sent[1])
    run(postback_event("action=select_policy&policy_id=cathay_med_2025"))
    # 鎖定訊息 + 自動回答原問題，不用重打
    assert "已為您鎖定商品" in sent[2][0].text
    assert sent[3][0].text.startswith("📌 查詢依據：【國泰人壽")
    assert "等待期幾天" in sent[3][0].text


def test_clarify_advisor_intent(sent):
    run(text_event("保險怎麼買比較好"))
    run(postback_event("action=clarify_intent&intent=advisor"))
    assert "方便聯繫的時段" in sent[1][0].text


# ---------------------------------------------------------------- 問題一隔離
def sheet_row(user, plan="終身壽險", amount="100萬元", name=""):
    return {"LINE User ID": user, "保險公司": "測試人壽",
            "保單號碼": "******1234", "繳別": "年繳", "總保費": "10,000元",
            "險種名稱": plan, "主/附約": "主約", "保額/計畫別": amount,
            "繳費年期": "20年", "LINE 顯示名稱": name}


def test_summarize_isolated_per_friend():
    rows = [sheet_row("UA", amount="100萬元"),
            sheet_row("UB", amount="900萬元")]
    a = summarize_user_policies(rows, target_user_id="UA")
    b = summarize_user_policies(rows, target_user_id="UB")
    assert a.coverage_by_category["壽險 / 儲蓄"]["numeric_sum"] == 1_000_000
    assert b.coverage_by_category["壽險 / 儲蓄"]["numeric_sum"] == 9_000_000


def test_db_benefit_and_policies_isolated_per_friend():
    d = dbmod.Database("sqlite://")
    d.init()
    assert d.save_benefit_summary("UA", make_bs("UA", daily=3000))
    assert d.save_benefit_summary("UB", make_bs("UB", daily=9000))
    assert d.get_benefit_summary("UA").items[0].amount_min == 3000
    assert d.get_benefit_summary("UB").items[0].amount_min == 9000
    assert d.get_benefit_summary("UC") is None
    sync_policy_rows(d, [sheet_row("UA", name="小明"),
                         sheet_row("UB", plan="醫療險", name="小華")])
    assert [p["product_name"] for p in d.user_policies("UA")] == ["終身壽險"]
    assert [p["product_name"] for p in d.user_policies("UB")] == ["醫療險"]
    # Sheets 顯示名稱同步進 DB，方便辨識歸屬
    assert d.get_display_name("UA") == "小明"
    assert d.get_display_name("UB") == "小華"


def test_personal_answer_isolated_per_friend(sent, monkeypatch):
    with main._consent_lock:
        main._consent_memory.update({"UA", "UB"})
    monkeypatch.setattr(
        main, "_load_checkup_summary",
        lambda uid: (summary_with_bs(uid, daily=3000 if uid == "UA" else 9000),
                     None))
    run(text_event("住院日額", user="UA"))
    run(text_event("住院日額", user="UB"))
    assert "3,000" in all_text(sent[0]) and "9,000" not in all_text(sent[0])
    assert "9,000" in all_text(sent[1]) and "3,000" not in all_text(sent[1])


def test_group_without_user_id_blocked_personal(sent):
    event = MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=GroupSource(type="group", group_id="G1"),
        message=TextMessageContent(type="text", id="1", text="保單健診",
                                   quote_token="q"))
    run(event)
    assert "一對一" in sent[0][0].text


# ---------------------------------------------------------------- 顯示名稱
def test_checkup_card_shows_friend_name():
    s = summary_with_bs()
    s.display_name = "小明"
    bubble = build_checkup_chart_bubble(s)
    assert "這是小明的保單健診" in str(bubble)
    text = format_user_summary_text(s)
    assert text.startswith("📊 這是小明的保單健診")


def test_checkup_card_fallback_you():
    s = summary_with_bs()
    bubble = build_checkup_chart_bubble(s)
    assert "這是您的保單健診" in str(bubble)
    assert format_user_summary_text(s).startswith("📊 這是您的保單健診")


def test_display_name_from_line_profile(sent, monkeypatch):
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (summary_with_bs(uid), None))
    monkeypatch.setattr(main, "_submit_background", lambda fn, *a: None)
    api = SimpleNamespace(
        get_profile=lambda uid: SimpleNamespace(display_name="小明"))
    run(text_event("保單健診"), api=api)
    assert "這是小明的保單健診" in all_text(sent[0])


def test_display_name_profile_failure_fallback(sent, monkeypatch):
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (summary_with_bs(uid), None))
    monkeypatch.setattr(main, "_submit_background", lambda fn, *a: None)

    def boom(uid):
        raise RuntimeError("profile unavailable")

    run(text_event("保單健診"), api=SimpleNamespace(get_profile=boom))
    assert "這是您的保單健診" in all_text(sent[0])


def test_db_benefit_meta_roundtrip():
    # 年繳保費/保單張數 meta 要存得回來，健診 KPI 才不會退回錯誤口徑
    d = dbmod.Database("sqlite://")
    d.init()
    d.save_benefit_summary("UA", make_bs("UA"))
    bs = d.get_benefit_summary("UA")
    assert bs.annual_premium_twd == 120_000 and bs.policy_count == 3


def test_db_old_table_columns_added():
    # 舊表缺 display_name/meta 欄位時 init 自動 ALTER 補上
    from sqlalchemy import inspect, text
    d = dbmod.Database("sqlite://")
    with d.engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, "
            "line_user_id VARCHAR(64) UNIQUE, assigned_agent_id VARCHAR(36), "
            "binding_status VARCHAR(20), lead_score INTEGER, "
            "lifecycle_stage VARCHAR(20), last_active_at DATETIME, "
            "created_at DATETIME)"))
        conn.execute(text(
            "CREATE TABLE benefit_summaries (line_user_id VARCHAR(64) "
            "PRIMARY KEY, source VARCHAR(20), items_json JSON, "
            "updated_at DATETIME)"))
    d.init()
    cols = {c["name"] for c in inspect(d.engine).get_columns("users")}
    assert "display_name" in cols
    cols = {c["name"]
            for c in inspect(d.engine).get_columns("benefit_summaries")}
    assert {"annual_premium_twd", "policy_count"} <= cols
    assert d.set_display_name("UA", "小明")
    assert d.get_display_name("UA") == "小明"


def test_db_display_name_roundtrip():
    d = dbmod.Database("sqlite://")
    d.init()
    assert d.get_display_name("UA") is None
    assert d.set_display_name("UA", "小明")
    assert d.get_display_name("UA") == "小明"
    assert d.get_display_name("UB") is None


# ---------------------------------------------------------------- Sheets 欄位
def test_sheets_headers_append_display_name():
    # 既有欄位順序不動，顯示名稱加在尾端；LINE User ID 仍是第 2 欄
    assert HEADERS[1] == "LINE User ID" and HEADERS[-1] == "LINE 顯示名稱"
    assert HEADERS.index("辨識備註") == len(HEADERS) - 2
    assert CONTACT_HEADERS == ["登記時間", "LINE User ID", "諮詢需求內容",
                               "LINE 顯示名稱"]


class FakeWorksheet:
    def __init__(self, first_row):
        self._first_row = first_row
        self.updated = []
        self.appended = []

    def row_values(self, n):
        return list(self._first_row)

    def update_cell(self, row, col, value):
        self.updated.append((row, col, value))

    def append_row(self, row, value_input_option=None):
        self.appended.append(row)

    def append_rows(self, rows, value_input_option=None):
        self.appended.extend(rows)


def test_sheets_old_table_gets_missing_header():
    exporter = PolicySheetsExporter.__new__(PolicySheetsExporter)
    exporter._spreadsheet = None
    exporter._worksheets = {}
    import threading
    exporter._lock = threading.Lock()
    old_headers = HEADERS[:-1]  # 舊表沒有顯示名稱欄
    ws = FakeWorksheet(old_headers)
    exporter._get_spreadsheet = lambda: SimpleNamespace(
        worksheet=lambda title: ws)
    exporter._get_worksheet("保單明細", HEADERS)
    assert ws.updated == [(1, len(HEADERS), "LINE 顯示名稱")]


def test_sheets_append_includes_display_name():
    from app.insurance_ai import CoverageItem, PolicyImageExtraction
    exporter = PolicySheetsExporter.__new__(PolicySheetsExporter)
    ws = FakeWorksheet(HEADERS)
    exporter.worksheet_name = "保單明細"
    exporter.contact_worksheet_name = "諮詢需求"
    exporter._get_worksheet = lambda title, headers: ws
    extraction = PolicyImageExtraction(
        is_insurance_document=True, insurer="測試人壽",
        policy_number="AB12345678", payment_frequency="年繳",
        total_premium="10,000元",
        coverages=[CoverageItem(plan_name="終身壽險", plan_type="主約",
                                sum_insured="100萬元", payment_term="20年")])
    assert exporter.append_policy_extraction(
        extraction=extraction, user_id="UA", display_name="小明") == 1
    row = ws.appended[0]
    assert row[1] == "UA" and row[-1] == "小明" and len(row) == len(HEADERS)
    exporter.append_contact_request("UA", "平日晚上", display_name="小明")
    assert ws.appended[-1][1] == "UA" and ws.appended[-1][-1] == "小明"
