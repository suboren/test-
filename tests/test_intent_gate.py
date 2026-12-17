"""六分類意圖閘門（Lin 規範 LINE_Bot.md）驗證案例。合成數字。"""
import pytest
from linebot.v3.messaging import FlexMessage, TextMessage

import app.main as main
from app import intent_gate
from tests.test_reply_pack import FakeApi, all_text, assert_one_pack, text_event


@pytest.fixture
def api(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(main, "_start_loading", lambda a, e: None)
    monkeypatch.setattr(main.registry, "_llm_route", lambda q, c: None)
    monkeypatch.setattr(main, "_llm_classify_intent", lambda t: None)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main.registry._user_active_policy.clear()
    main._pending_clarify.clear()
    main._last_clarify_card_at.clear()
    main._sent_events.clear()
    main.preclaim.sessions.clear("U1")
    main.pending_contacts.discard("U1")
    return fake


@pytest.mark.parametrize("q,expected", [
    ("早安", intent_gate.CHITCHAT), ("謝謝", intent_gate.CHITCHAT),
    ("我很開心", intent_gate.CHITCHAT), ("哈哈", intent_gate.CHITCHAT),
    ("今天好熱", intent_gate.CHITCHAT),
    ("明天台北會下雨嗎", intent_gate.OUT_OF_SCOPE),
    ("今日天氣", intent_gate.OUT_OF_SCOPE),
    ("我要圍棋教學", intent_gate.OUT_OF_SCOPE),
    ("我有買嗎？有賠嗎？", intent_gate.UNCLEAR_INSURANCE),
    ("幫我查我的保障金額", intent_gate.POLICY_COVERAGE),
    ("幫我轉真人", intent_gate.HUMAN_ADVISOR),
])
def test_rule_classification(q, expected):
    assert intent_gate.classify_by_rules(q).intent == expected


@pytest.mark.parametrize("q", ["早安", "謝謝", "我很開心"])
def test_chitchat_single_friendly_text_no_menu(api, q):
    main.handle_text_message(api, text_event(q))
    assert_one_pack(api)
    msg = api.replies[0][0]
    assert isinstance(msg, TextMessage) and msg.quick_reply is None


def test_out_of_scope_no_card(api):
    main.handle_text_message(api, text_event("明天台北會下雨嗎"))
    assert_one_pack(api)
    msg = api.replies[0][0]
    assert isinstance(msg, TextMessage)
    assert "這方面我沒有資訊" in msg.text and "下方選單" in msg.text


def test_unclear_insurance_pops_card_once(api):
    main.handle_text_message(api, text_event("我有買嗎？有賠嗎？"))
    assert_one_pack(api)
    card = api.replies[0][0]
    assert isinstance(card, FlexMessage)
    text = all_text(api.replies[0])
    assert "您剛傳的訊息" in text and "您剛剛問" not in text
    assert "不太確定您想查詢哪一項" in card.alt_text


def test_coverage_goes_personal_flow(api, monkeypatch):
    from tests.test_personal_query_routing import summary_with_bs
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (summary_with_bs(uid), None))
    main.handle_text_message(api, text_event("幫我查我的保障金額"))
    assert_one_pack(api)
    assert "保障" in all_text(api.replies[0])


def test_consecutive_chitchat_no_card_wash(api):
    main.handle_text_message(api, text_event("哈哈"))
    main.handle_text_message(api, text_event("今天好熱"))
    assert len(api.replies) == 2
    assert all(isinstance(r[0], TextMessage) for r in api.replies)


def test_cooldown_no_repop_card(api):
    main.handle_text_message(api, text_event("我有買嗎？有賠嗎？"))
    main.handle_text_message(api, text_event("哈哈"))  # 沒點卡傳閒聊
    main.handle_text_message(api, text_event("保險有賠嗎"))  # 冷卻不重彈
    kinds = [type(r[0]).__name__ for r in api.replies]
    assert kinds == ["FlexMessage", "TextMessage", "TextMessage"]
    assert "不重複跳選單" in api.replies[2][0].text


def test_llm_only_for_ambiguous_and_fallback():
    calls = []

    def boom(t):
        calls.append(t)
        raise RuntimeError("gemini down")

    # 明確閒聊不呼叫 LLM
    r = intent_gate.classify_intent("早安", boom)
    assert r.intent == intent_gate.CHITCHAT and calls == []
    # 模糊保險 LLM 失敗 → 規則 fallback UNCLEAR
    r = intent_gate.classify_intent("我有買嗎？有賠嗎？", boom)
    assert r.intent == intent_gate.UNCLEAR_INSURANCE
    assert r.source == "rule_fallback" and len(calls) == 1
    # 低信心不採信
    r = intent_gate.classify_intent(
        "我有買嗎？有賠嗎？",
        lambda t: {"intent": "CHITCHAT", "confidence": 0.5, "reply": "hi"})
    assert r.intent == intent_gate.UNCLEAR_INSURANCE
    # 高信心採信
    r = intent_gate.classify_intent(
        "我有買嗎？有賠嗎？",
        lambda t: {"intent": "POLICY_COVERAGE", "confidence": 0.9,
                   "reply": ""})
    assert r.intent == intent_gate.POLICY_COVERAGE and r.source == "llm"
