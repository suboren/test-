"""保單健診圖表卡片 + 引導式問答測試。"""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage, TextMessage
from linebot.v3.webhooks import (
    MessageEvent, PostbackContent, PostbackEvent, TextMessageContent, UserSource,
)

import app.main as main
from app import checkup_chart, checkup_guide
from app.policy_analytics import UserPolicySummary


def sample_summary() -> UserPolicySummary:
    s = UserPolicySummary(user_id="U1", matched_rows=30, policy_count=23,
                          estimated_annual_premium=120942)
    s.coverage_by_category = {
        "癌症 / 重大傷病": {"numeric_sum": 1_800_000, "non_numeric_items": []},
        "意外險": {"numeric_sum": 1_631_000, "non_numeric_items": []},
        "醫療險": {"numeric_sum": 167_301, "non_numeric_items": ["住院醫療（計畫二）"]},
        "壽險 / 儲蓄": {"numeric_sum": 1_478_000, "non_numeric_items": []},
        "其他 / 附約": {"numeric_sum": 500_000, "non_numeric_items": []},
    }
    return s


def _all_texts(node):
    if isinstance(node, dict):
        if node.get("type") == "text":
            yield node.get("text", "")
        for v in node.values():
            yield from _all_texts(v)
    elif isinstance(node, list):
        for v in node:
            yield from _all_texts(v)


def _bar_widths(bubble):
    widths = []
    def walk(node):
        if isinstance(node, dict):
            if str(node.get("width", "")).endswith("%"):
                widths.append(node["width"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(bubble)
    return widths


# ---------------------------------------------------------------- 圖表卡片
def test_format_wan_and_full():
    assert checkup_chart.format_wan(1_800_000) == "180.0 萬元"
    assert checkup_chart.format_wan(167_301) == "16.7 萬元"
    assert checkup_chart.format_wan(1_631_000) == "163.1 萬元"
    assert checkup_chart.format_wan(5_000) == "5,000 元"
    assert checkup_chart.format_full(1_800_000) == "1,800,000 元"


def test_bar_percent_proportion():
    assert checkup_chart.bar_percent(1_800_000, 1_800_000) == 100.0
    assert checkup_chart.bar_percent(900_000, 1_800_000) == 50.0
    assert checkup_chart.bar_percent(167_301, 1_800_000) == 9.3
    assert checkup_chart.bar_percent(0, 1_800_000) == 0.0
    assert checkup_chart.bar_percent(100, 0) == 0.0
    assert checkup_chart.bar_percent(1, 1_800_000) == 2.0  # 極小值保底可見


def test_chart_card_structure_and_amounts():
    bubble = checkup_chart.build_checkup_chart_bubble(sample_summary())
    assert bubble["header"]["backgroundColor"] == "#1B4F72"
    texts = list(_all_texts(bubble))
    joined = "\n".join(texts)
    assert "📊 保單健診" in joined
    assert "23 張" in joined and "30 筆明細" in joined
    assert "約 120,942 元" in joined
    # 依保額由大到小，最大值 100%，其餘依比例
    assert _bar_widths(bubble) == ["100%", "90.6%", "82.1%", "27.8%", "9.3%"]
    assert "180.0 萬元" in joined and "1,800,000 元" in joined
    assert "16.7 萬元" in joined and "167,301 元" in joined
    assert "佔 " in joined  # 險種佔比
    assert "住院醫療（計畫二）" in joined  # 非固定保額項目
    card = checkup_chart.build_checkup_chart_card(sample_summary())
    assert isinstance(card, FlexMessage)
    assert "23 張" in card.alt_text


def test_chart_empty_summary_returns_none():
    empty = UserPolicySummary(user_id="U1", matched_rows=0)
    assert checkup_chart.build_checkup_chart_bubble(empty) is None
    assert checkup_chart.build_checkup_chart_card(empty) is None


def test_chart_no_numeric_coverage_still_shows_kpi():
    s = UserPolicySummary(user_id="U1", matched_rows=2, policy_count=1,
                          estimated_annual_premium=12000)
    s.coverage_by_category = {
        "醫療險": {"numeric_sum": 0, "non_numeric_items": ["住院日額（每日1000元）"]}}
    bubble = checkup_chart.build_checkup_chart_bubble(s)
    joined = "\n".join(_all_texts(bubble))
    assert "1 張" in joined and "尚無可辨識的固定保額" in joined
    assert _bar_widths(bubble) == []


# ---------------------------------------------------------------- 引導問答
def test_question_card_lists_unasked_and_advisor():
    card = checkup_guide.build_question_card(asked={"gap", "premium"})
    d = card.contents.to_dict()
    labels = [c["action"]["label"] for c in d["footer"]["contents"]]
    datas = [c["action"]["data"] for c in d["footer"]["contents"]]
    assert "我的保障缺口在哪？" not in labels
    assert "醫療險夠不夠？" in labels
    assert "action=checkup_q&q=medical" in datas
    assert labels[-1] == "👨‍💼 找顧問討論"
    assert datas[-1] == "action=contact_advisor"


def test_question_card_all_asked():
    card = checkup_guide.build_question_card(
        asked={code for code, _ in checkup_guide.QUESTIONS})
    d = card.contents.to_dict()
    labels = [c["action"]["label"] for c in d["footer"]["contents"]]
    assert labels == ["重新保單健診", "👨‍💼 找顧問討論"]


def test_rule_answers_cite_numbers():
    s = sample_summary()
    gap = checkup_guide.rule_answer("gap", s)
    assert "180.0 萬元" in gap and "佔總保額" in gap
    premium = checkup_guide.rule_answer("premium", s)
    assert "120,942 元" in premium and "10,078" in premium  # 月平均
    medical = checkup_guide.rule_answer("medical", s)
    assert "16.7 萬元" in medical and "計畫二" in medical
    cancer = checkup_guide.rule_answer("cancer", s)
    assert "180.0 萬元" in cancer
    accident = checkup_guide.rule_answer("accident", s)
    assert "163.1 萬元" in accident
    for ans in (gap, premium, medical, cancer, accident):
        assert checkup_guide.DISCLAIMER in ans


def test_rule_answer_expiry_from_db_policies():
    today = date(2026, 12, 16)
    policies = [
        {"insurer_name": "新光人壽", "product_name": "醫療附約",
         "policy_status": "active", "expiry_date": today + timedelta(days=60),
         "next_billing_date": today + timedelta(days=10), "paid_up": False},
        {"insurer_name": "富邦人壽", "product_name": "防癌附約",
         "policy_status": "active", "expiry_date": None,
         "next_billing_date": None, "paid_up": True},
    ]
    ans = checkup_guide.rule_answer("expiry", sample_summary(), policies, today)
    assert "醫療附約" in ans and "到期" in ans and "下次繳費日" in ans
    assert "已繳費期滿" in ans and "防癌附約" in ans
    # 無 DB 資料：引導先同步，不捏造日期
    ans2 = checkup_guide.rule_answer("expiry", sample_summary(), [], today)
    assert "同步保單" in ans2


def test_answer_without_gemini_uses_rules(monkeypatch):
    monkeypatch.setattr(checkup_guide.config, "gemini_configured", lambda: False)
    ans = checkup_guide.answer_question("cancer", sample_summary())
    assert "180.0 萬元" in ans


def test_answer_gemini_failure_falls_back(monkeypatch):
    monkeypatch.setattr(checkup_guide.config, "gemini_configured", lambda: True)
    def boom(*a, **kw):
        raise RuntimeError("503")
    monkeypatch.setattr(checkup_guide.config, "generate_content", boom)
    ans = checkup_guide.answer_question("medical", sample_summary())
    assert "16.7 萬元" in ans


# ---------------------------------------------------------------- 主流程串接
@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(main, "generate_policy_checkup_guide",
                        lambda summary: "AI 健診建議內容")
    monkeypatch.setattr(checkup_guide.config, "gemini_configured", lambda: False)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    checkup_guide.sessions.clear("U1")
    return out


_seq = [1000]


def _eid():
    _seq[0] += 1
    return f"c{_seq[0]}"


def text_event(text, user="U1"):
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text, quote_token="q"))


def postback_event(data, user="U1"):
    return PostbackEvent(
        type="postback", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data))


def run(event):
    main._dispatch(SimpleNamespace(),
                   SimpleNamespace(get_message_content=lambda mid: b"img"), event)


ROWS = [
    {"LINE User ID": "U1", "保險公司": "國泰人壽", "保單號碼": "******1234",
     "繳別": "年繳", "總保費": "120,942元", "險種名稱": "防癌終身健康保險",
     "主/附約": "主約", "保額/計畫別": "180萬元", "繳費年期": "20年"},
]


def test_checkup_sends_chart_ai_and_question_card(sent, monkeypatch):
    # 速度優化後：圖表+問題卡先 reply，AI 建議背景 push（不擋圖表）
    monkeypatch.setattr(main, "sheets_exporter",
                        SimpleNamespace(fetch_all_records=lambda: ROWS))
    pushed = []
    monkeypatch.setattr(main, "_submit_background",
                        lambda fn, *a: pushed.append((fn, a)))
    main._invalidate_checkup_cache()
    run(text_event("保單健診"))
    msgs = sent[0]
    assert isinstance(msgs[0], FlexMessage)          # 圖表卡片先送
    assert isinstance(msgs[1], FlexMessage)          # 問題點選卡
    assert pushed and pushed[0][0] is main._push_checkup_guide  # AI 背景 push
    labels = [c["action"]["label"]
              for c in msgs[1].contents.to_dict()["footer"]["contents"]]
    assert "我的保障缺口在哪？" in labels


def test_checkup_chart_failure_falls_back_to_text(sent, monkeypatch):
    monkeypatch.setattr(main, "sheets_exporter",
                        SimpleNamespace(fetch_all_records=lambda: ROWS))
    def boom(summary):
        raise RuntimeError("flex invalid")
    monkeypatch.setattr(main, "build_checkup_chart_card", boom)
    monkeypatch.setattr(main, "_submit_background", lambda fn, *a: None)
    main._invalidate_checkup_cache()
    run(text_event("保單健診"))
    assert isinstance(sent[0][0], TextMessage)
    assert "個人保單保費與保障摘要" in sent[0][0].text
    assert isinstance(sent[0][1], FlexMessage)  # 問題卡照常


def test_checkup_empty_keeps_guidance(sent, monkeypatch):
    monkeypatch.setattr(main, "sheets_exporter",
                        SimpleNamespace(fetch_all_records=lambda: []))
    main._invalidate_checkup_cache()
    run(text_event("保單健診"))
    assert len(sent[0]) == 1
    assert "還找不到您的保單建檔紀錄" in sent[0][0].text


def test_guided_question_flow_no_repeat_recommendation(sent, monkeypatch):
    monkeypatch.setattr(main, "sheets_exporter",
                        SimpleNamespace(fetch_all_records=lambda: ROWS))
    monkeypatch.setattr(main, "_submit_background", lambda fn, *a: None)
    main._invalidate_checkup_cache()
    run(text_event("保單健診"))
    run(postback_event("action=checkup_q&q=cancer"))
    answer, card = sent[1]
    assert "180.0 萬元" in answer.text
    labels = [c["action"]["label"]
              for c in card.contents.to_dict()["footer"]["contents"]]
    assert "癌症保障夠嗎？" not in labels       # 已問不重複推薦
    assert "我的保障缺口在哪？" in labels
    assert labels[-1] == "👨‍💼 找顧問討論"
    # 重複點同一題仍可回答（postback 不進 dedupe）
    run(postback_event("action=checkup_q&q=cancer"))
    assert "180.0 萬元" in sent[2][0].text
