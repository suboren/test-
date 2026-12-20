"""Lin 2026-12-20 實測 bug：編號前綴污染意圖 + 條款裸露長 URL。"""
import pytest
from linebot.v3.messaging import FlexMessage, TextMessage

import app.main as main
from app import intent_gate, product_catalog as pc
from app.text_utils import strip_number_prefix
from tests.test_reply_pack import FakeApi, all_text, text_event


@pytest.fixture
def api(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(main, "_start_loading", lambda a, e: None)
    monkeypatch.setattr(main.registry, "_llm_route", lambda q, c: None)
    monkeypatch.setattr(main, "_llm_classify_intent", lambda t, last="NONE": None)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main._last_product_context.clear()
    main._sent_events.clear()
    return fake


@pytest.mark.parametrize("raw,expected", [
    ("5. 我很開心", "我很開心"),
    ("5、我很開心", "我很開心"),
    ("(5) 我很開心", "我很開心"),
    ("（5）我很開心", "我很開心"),
    ("2. 商品查詢", "商品查詢"),
    ("30歲 男 比較住院日額", "30歲 男 比較住院日額"),
    ("5.5萬保額", "5.5萬保額"),
])
def test_strip_number_prefix(raw, expected):
    assert strip_number_prefix(raw) == expected


def test_numbered_chitchat_is_chitchat():
    r = intent_gate.classify_by_rules("5. 我很開心")
    assert r.intent == intent_gate.CHITCHAT
    assert "心情很棒" in r.reply


def test_numbered_product_query_enters_product_flow(api):
    assert pc.parse_product_command("2. 商品查詢")["kind"] == "categories"
    main.handle_text_message(api, text_event("2. 商品查詢（點一個情境看"))
    assert "這方面我沒有資訊" not in all_text(api.replies[-1])


def test_numbered_more_still_product_more(api):
    main.handle_text_message(api, text_event("商品查詢"))
    assert intent_gate.classify_by_rules(
        "4. 還有嗎", intent_gate.PRODUCT_MENU).intent == intent_gate.PRODUCT_MORE
    main.handle_text_message(api, text_event("4. 還有嗎"))
    text = all_text(api.replies[-1])
    assert "312" in text and "這方面我沒有資訊" not in text


def test_numbered_chitchat_single_friendly_reply(api):
    main.handle_text_message(api, text_event("5. 我很開心"))
    msgs = api.replies[-1]
    assert len(msgs) == 1
    assert isinstance(msgs[0], TextMessage) and "心情很棒" in msgs[0].text


def test_search_card_terms_uri_button_no_raw_url():
    url = ("https://www.fubon.com/life/api/v1/files/13704/open/"
           "%E5%AF%8C%E9%82%A6%E4%BA%BA%E5%A3%BD.pdf")
    card = pc.build_approved_products_card([{
        "insurer": "富邦人壽",
        "raw_name": "富邦人壽外幣計價真吉富變額壽險",
        "benefit_tags": ["壽險"],
        "terms_url": url,
    }])
    assert isinstance(card, FlexMessage)
    d = card.to_dict()
    texts, actions = [], []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "text":
                texts.append(node.get("text", ""))
            if node.get("type") == "button":
                actions.append(node["action"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(d)
    assert not any("http" in t for t in texts)  # 不裸露長 URL
    uri_actions = [a for a in actions if a.get("type") == "uri"]
    assert uri_actions and uri_actions[0]["uri"] == url
    assert "看官方條款" in uri_actions[0]["label"]
    assert any("實際以保險公司條款為準" in t for t in texts)  # 免責保留
