"""商品追問/未收錄意圖（Lin 2026-12-19 規格，適配 312 款真實資料）。

驗收 6 案例：PRODUCT_MORE / PRODUCT_UNAVAILABLE 不可落入
OUT_OF_SCOPE「這方面我沒有資訊」；閒聊/天氣不被商品追問攔截。
"""
import time

import pytest
from linebot.v3.messaging import FlexMessage, TextMessage

import app.main as main
from app import intent_gate, product_catalog as pc
from tests.test_reply_pack import FakeApi, all_text, postback_event, text_event


@pytest.fixture
def api(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(main, "_start_loading", lambda a, e: None)
    monkeypatch.setattr(main.registry, "_llm_route", lambda q, c: None)
    monkeypatch.setattr(main, "_llm_classify_intent", lambda t, last="NONE": None)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main.registry._user_active_policy.clear()
    main._pending_clarify.clear()
    main._last_clarify_card_at.clear()
    main._last_product_context.clear()
    main._sent_events.clear()
    main.preclaim.sessions.clear("U1")
    main.pending_contacts.discard("U1")
    return fake


def _open_product_menu(api):
    main.handle_text_message(api, text_event("商品查詢"))
    assert main._get_product_context("U1")[0] == intent_gate.PRODUCT_MENU


# 案例1：剛看完商品卡，完整句追問
def test_case1_more_products_full_sentence(api):
    _open_product_menu(api)
    main.handle_text_message(api, text_event("還有其他款商品"))
    text = all_text(api.replies[-1])
    assert "這方面我沒有資訊" not in text
    assert "312" in text and "醫療" in text and "57" in text
    assert "找顧問幫我查" in text


# 案例2：省略主詞短句追問（接住 last_intent）
@pytest.mark.parametrize("q", ["還有嗎", "別家呢", "只有這些嗎"])
def test_case2_more_products_short_followup(api, q):
    _open_product_menu(api)
    main.handle_text_message(api, text_event(q))
    text = all_text(api.replies[-1])
    assert isinstance(api.replies[-1][0], FlexMessage)
    assert "這方面我沒有資訊" not in text and "312" in text


def test_case2_category_context_kept(api):
    main.handle_postback(api, postback_event("action=product_category&cat=medical"))
    assert main._get_product_context("U1") == (intent_gate.PRODUCT_MENU, "medical")
    main.handle_text_message(api, text_event("還有嗎"))
    text = all_text(api.replies[-1])
    assert "醫療" in text and "57" in text and "312" in text


# 案例3（適配）：重大傷病/意外/長照已收錄，正確引導類別而非說未匯入
@pytest.mark.parametrize("q,expect", [
    ("有重大傷病嗎", ("醫療", "57")),
    ("可以查意外險或長照嗎", ("意外傷害", "8")),
])
def test_case3_available_category_guided(api, q, expect):
    main.handle_text_message(api, text_event(q))
    text = all_text(api.replies[-1])
    assert "這方面我沒有資訊" not in text
    assert "尚未匯入" not in text and "還沒匯入" not in text
    for part in expect:
        assert part in text


# 案例4：未收錄保險公司
@pytest.mark.parametrize("q,company", [
    ("有南山嗎", "南山人壽"),
    ("我想看凱基人壽的醫療險", "凱基人壽"),
    ("有新光商品嗎", "新光"),
])
def test_case4_unavailable_insurer(api, q, company):
    main.handle_text_message(api, text_event(q))
    text = all_text(api.replies[-1])
    assert "這方面我沒有資訊" not in text
    assert company in text and "312" in text and "找顧問幫我查" in text


def test_case4_shinkong_wording_accurate(api):
    main.handle_text_message(api, text_event("有新光商品嗎"))
    text = all_text(api.replies[-1])
    assert "1 款精選手術條款" in text  # 不可說完全沒收錄新光


# 案例5：閒聊不跳選單（即使剛看完商品卡）
def test_case5_chitchat_not_intercepted(api):
    _open_product_menu(api)
    main.handle_text_message(api, text_event("我很開心"))
    msg = api.replies[-1][0]
    assert isinstance(msg, TextMessage) and msg.quick_reply is None
    assert "心情很棒" in msg.text


# 案例6：真正超出範圍
def test_case6_out_of_scope_weather(api):
    _open_product_menu(api)
    main.handle_text_message(api, text_event("今天台北會下雨嗎"))
    msg = api.replies[-1][0]
    assert isinstance(msg, TextMessage)
    assert "這方面我沒有資訊" in msg.text and "312" not in msg.text


# last_intent 過期：無主詞短句不再誤判為商品追問
def test_expired_context_short_followup_not_product(api):
    _open_product_menu(api)
    with main._last_product_context_lock:
        intent, cat, _exp = main._last_product_context["U1"]
        main._last_product_context["U1"] = (intent, cat, time.time() - 1)
    assert main._get_product_context("U1") == (None, "")
    assert intent_gate.classify_by_rules("還有嗎").intent == intent_gate.OUT_OF_SCOPE
    main.handle_text_message(api, text_event("還有嗎"))
    assert "這方面我沒有資訊" in all_text(api.replies[-1])


# 規則層分類
@pytest.mark.parametrize("q,last,expected", [
    ("還有其他款商品", "PRODUCT_MENU", intent_gate.PRODUCT_MORE),
    ("還有嗎", "PRODUCT_MENU", intent_gate.PRODUCT_MORE),
    ("別家呢", "PRODUCT_MENU", intent_gate.PRODUCT_MORE),
    ("有南山嗎", None, intent_gate.PRODUCT_UNAVAILABLE),
    ("有重大傷病嗎", None, intent_gate.PRODUCT_MORE),
    ("我很開心", "PRODUCT_MENU", intent_gate.CHITCHAT),
    ("今天台北會下雨嗎", "PRODUCT_MENU", intent_gate.OUT_OF_SCOPE),
    ("我有重大傷病保障嗎", None, intent_gate.POLICY_COVERAGE),
])
def test_rule_intents(q, last, expected):
    assert intent_gate.classify_by_rules(q, last).intent == expected


# Flex 卡：底部出口按鈕 + shrink-to-fit 防截斷
def test_category_card_more_button_and_shrink():
    card = pc.build_category_card().to_dict()
    texts = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "button":
                texts.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(card)
    labels = [b["action"]["label"] for b in texts]
    assert "沒有看到想找的商品？" in labels
    assert all(b.get("adjustMode") == "shrink-to-fit" for b in texts)
    more = [b for b in texts if b["action"]["label"] == "沒有看到想找的商品？"][0]
    assert "product_more" in more["action"]["data"]


def test_product_more_postback(api):
    _open_product_menu(api)
    main.handle_postback(api, postback_event("action=product_more"))
    text = all_text(api.replies[-1])
    assert "312" in text and "找顧問幫我查" in text
    assert len(api.replies[-1]) == 1
