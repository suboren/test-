"""為什麼需要保險：主題卡、疑慮換位思考、數字來源、跳轉、Gemini fallback。"""
import json
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage, TextMessage
from linebot.v3.webhooks import (
    MessageEvent, PostbackContent, PostbackEvent, TextMessageContent, UserSource,
)

import app.main as main
from app import insurance_education as edu


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(edu.config, "gemini_configured", lambda: False)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    yield out


_seq = [3000]


def text_event(text, user="U1"):
    _seq[0] += 1
    return MessageEvent(
        type="message", mode="active", timestamp=0,
        webhook_event_id=f"e{_seq[0]}", reply_token="x",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text, quote_token="q"))


def postback_event(data, user="U1"):
    _seq[0] += 1
    return PostbackEvent(
        type="postback", mode="active", timestamp=0,
        webhook_event_id=f"e{_seq[0]}", reply_token="x",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data))


def run(event):
    main._dispatch(SimpleNamespace(), SimpleNamespace(), event)


def card_text(msg):
    return json.dumps(msg.contents.to_dict(), ensure_ascii=False)


# ---------------------------------------------------------------- 主題卡
def test_topic_card_has_four_topics():
    text = card_text(edu.build_topic_card())
    for code in edu.TOPICS:
        assert f"action=edu_topic&topic={code}" in text
    assert "為什麼需要保險" in text and "沒有保險會怎樣" in text
    assert "常見疑慮" in text and "怎麼開始" in text


def test_trigger_text_opens_topic_card(sent):
    run(text_event("為什麼需要保險"))
    assert isinstance(sent[0][0], FlexMessage)
    assert "action=edu_topic" in card_text(sent[0][0])


def test_topic_content_with_evidence_sources():
    without_short = edu.messages_for_topic("without")[0].text
    assert len(without_short) <= 320 and "看詳細說明" in without_short
    without = edu.topic_detail_text("without")
    # 數字引用 evidence 並標來源，不恐嚇、不保證理賠（詳細層）
    assert "衛福部公告" in without
    assert "台灣癌症基金會" in without
    assert "主計總處" in without
    assert "一般市場經驗區間" in without
    assert "不保證理賠" in without
    why = edu.topic_detail_text("why")
    assert "風險" in why and "不是投資" in why
    start = edu.messages_for_topic("start")[0].text
    assert "先醫療" in start and "保單規劃" in start


def test_next_step_card_jumps():
    text = card_text(edu.build_next_step_card())
    assert "action=start_planning" in text       # 跳保單規劃
    assert "action=run_policy_checkup" in text   # 跳健診
    assert "action=contact_advisor" in text      # 找顧問
    assert "action=edu_menu" in text             # 回主題


def test_postback_topic_and_concerns(sent):
    run(postback_event("action=edu_topic&topic=without"))
    assert isinstance(sent[0][0], TextMessage)
    assert "沒有保險" in sent[0][0].text
    run(postback_event("action=edu_topic&topic=concerns"))
    assert "action=edu_concern" in card_text(sent[1][0])
    run(postback_event("action=edu_concern&code=nhi"))
    assert "健保" in sent[2][0].text and "看詳細說明" in sent[2][0].text
    assert "衛福部公告" in edu.concern_text("nhi")


# ---------------------------------------------------------------- 疑慮對應
@pytest.mark.parametrize("text,code", [
    ("我還年輕，保險用不到吧", "young"),
    ("保險都是騙人的", "scam"),
    ("保費太貴買不起", "expensive"),
    ("有健保就夠了", "nhi"),
    ("買了沒用到很浪費", "wasted"),
])
def test_concern_keyword_matching(text, code):
    assert edu.match_concern(text) == code
    assert edu.is_concern_text(text)


def test_concern_text_structure():
    for code in edu.CONCERNS:
        text = edu.concern_text(code)
        assert "換位想" in text            # 背後真正擔心
        assert "低壓下一步" in text
        assert "不保證理賠" in text        # 免責
        assert "保證理賠" not in text.replace("不保證理賠", "")


def test_free_text_concern_routed(sent):
    run(text_event("我覺得保險沒用"))
    assert "換位想" in sent[0][0].text
    assert isinstance(sent[0][1], FlexMessage)  # 下一步卡


def test_terms_question_not_intercepted():
    # 一般條款問題不被疑慮路由攔截
    assert not edu.is_concern_text("國泰真康順手術賠多少")
    assert not edu.is_concern_text("等待期幾天")
    assert not edu.is_concern_text("保單規劃")


# ---------------------------------------------------------------- Gemini
def test_gemini_fallback_to_rule(monkeypatch):
    monkeypatch.setattr(edu.config, "gemini_configured", lambda: True)

    def boom(prompt):
        raise RuntimeError("503")

    monkeypatch.setattr(edu.config, "generate_content", boom)
    text = edu.respond_to_concern("有健保就夠了")
    assert "換位想" in text and "看詳細說明" in text  # 規則短版
    assert "衛福部公告" in edu.concern_text("nhi")


def test_gemini_prompt_constrained(monkeypatch):
    monkeypatch.setattr(edu.config, "gemini_configured", lambda: True)
    captured = {}

    def fake(prompt):
        captured["prompt"] = prompt
        return SimpleNamespace(text="同理回應內容")

    monkeypatch.setattr(edu.config, "generate_content", fake)
    text = edu.respond_to_concern("我覺得保險沒用")
    assert "同理回應內容" in text and len(text) <= 320
    assert "不保證理賠" in edu.concern_text("scam")
    # prompt 限制：同理、數字引用 evidence、不得捏造保費/給付、不恐嚇
    assert "換位思考" in captured["prompt"]
    assert "嚴禁捏造保費" in captured["prompt"]
    assert "衛福部公告" in captured["prompt"]  # evidence 清單有餵入


def test_no_consent_needed(sent):
    # 公開教育內容：未同意用戶也能看（同商品查詢）
    run(text_event("為什麼需要保險", user="U_NEW_EDU"))
    assert isinstance(sent[0][0], FlexMessage)
