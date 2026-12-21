"""一輪一包回覆（Lin 2026-12-17）：不要一直跑出訊息。

每位好友每輪只送一則，送完等回覆；無關問題明說無此資訊一則，
保險相關但模糊才用意圖確認卡。合成數字。
"""
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage, TextMessage
from linebot.v3.webhooks import (
    MessageEvent, PostbackContent, PostbackEvent, TextMessageContent,
    UserSource,
)

import app.main as main
from app import personal_query
from app.flex_menus import build_insurance_main_menu
from app.reply_pack import coalesce_messages
from tests.test_personal_query_routing import summary_with_bs

_seq = [9000]


def _eid():
    _seq[0] += 1
    return f"rp{_seq[0]}"


def text_event(text, user="U1"):
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="token", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text,
                                   quote_token="q"))


def postback_event(data, user="U1"):
    return PostbackEvent(
        type="postback", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="token", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data))


class FakeApi:
    def __init__(self):
        self.replies = []
        self.pushes = []

    def reply_message(self, req):
        self.replies.append(req.messages)

    def push_message(self, req):
        self.pushes.append(req.messages)

    def show_loading_animation(self, req):
        pass

    def get_profile(self, uid):
        return SimpleNamespace(display_name="測試好友")


@pytest.fixture
def api(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(main, "_start_loading", lambda a, e: None)
    monkeypatch.setattr(main.registry, "_llm_route", lambda q, c: None)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main.registry._user_active_policy.clear()
    main._pending_clarify.clear()
    main._sent_events.clear()
    main.preclaim.sessions.clear("U1")
    main.pending_contacts.discard("U1")
    return fake


def all_text(messages):
    parts = []
    for m in messages:
        if isinstance(m, TextMessage):
            parts.append(m.text)
        else:
            parts.append(str(m.to_dict()))
    return " ".join(parts)


def assert_one_pack(api):
    assert len(api.replies) == 1, api.replies
    assert len(api.replies[0]) == 1, api.replies[0]
    assert api.pushes == []


# ---------------------------------------------------------------- 合併單元
def test_coalesce_texts_into_one():
    out = coalesce_messages([TextMessage(text="第一"), TextMessage(text="第二")])
    assert len(out) == 1 and out[0].text == "第一\n\n第二"


def test_coalesce_text_and_card_embeds_text():
    out = coalesce_messages([TextMessage(text="提示文字"),
                             build_insurance_main_menu(),
                             TextMessage(text="結尾文字")])
    assert len(out) == 1 and isinstance(out[0], FlexMessage)
    body = str(out[0].to_dict())
    assert "提示文字" in body and "結尾文字" in body


def test_coalesce_two_cards_carousel():
    out = coalesce_messages([build_insurance_main_menu(),
                             personal_query.build_clarify_card("保險怎麼買")])
    assert len(out) == 1
    contents = out[0].contents.to_dict()
    assert contents["type"] == "carousel" and len(contents["contents"]) == 2


# ---------------------------------------------------------------- 主要流程一包
def test_main_menu_one_pack(api):
    main.handle_text_message(api, text_event("主選單"))
    assert_one_pack(api)
    assert main.WEB_MENU_URL in all_text(api.replies[0])
    assert api.replies[0][0].quick_reply is not None


def test_unrelated_question_single_no_info(api):
    # 截圖實例：「我要圍棋教學」與保險無關 → 一則無資訊，不套意圖確認卡
    main.handle_text_message(api, text_event("我要圍棋教學"))
    assert_one_pack(api)
    msg = api.replies[0][0]
    assert isinstance(msg, TextMessage)
    assert "這方面我沒有資訊" in msg.text
    assert "下方選單" in msg.text  # 引導 rich menu，不跳三選一卡
    assert msg.quick_reply is None


@pytest.mark.parametrize("q", ["今天天氣如何", "推薦一家拉麵店", "幫我寫一首詩"])
def test_other_unrelated_questions_no_info(api, q):
    main.handle_text_message(api, text_event(q))
    assert_one_pack(api)
    assert "這方面我沒有資訊" in api.replies[0][0].text


def test_greeting_single_reply(api):
    main.handle_text_message(api, text_event("你好"))
    assert_one_pack(api)
    assert "保險助理" in api.replies[0][0].text


def test_insurance_ambiguous_uses_clarify_card_one_pack(api):
    main.handle_text_message(api, text_event("保險怎麼買比較好"))
    assert_one_pack(api)
    assert isinstance(api.replies[0][0], FlexMessage)
    text = all_text(api.replies[0])
    assert "查我的保障" in text and "查商品條款" in text and "找顧問" in text


def test_personal_query_one_pack(api, monkeypatch):
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (summary_with_bs(uid), None))
    main.handle_text_message(api, text_event("住院日額"))
    assert_one_pack(api)
    assert "3,000" in all_text(api.replies[0])


def test_terms_selector_one_pack(api):
    main.handle_text_message(api, text_event("條款裡等待期怎麼寫？"))
    assert_one_pack(api)
    assert "請選擇要查詢的保單商品" in all_text(api.replies[0])


def test_checkup_one_pack_no_background_push(api, monkeypatch):
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (summary_with_bs(uid), None))
    main.handle_text_message(api, text_event("保單健診"))
    # 同輪 reply 兩則（圖表卡+問題卡各自自然高度，不合成等高 carousel
    # 留空白；Lin 2026-12-21），不背景 push 第二包
    assert len(api.replies) == 1 and api.pushes == []
    msgs = api.replies[0]
    assert len(msgs) == 2
    assert all(m.contents.to_dict()["type"] == "bubble" for m in msgs)
    qbody = msgs[1].contents.to_dict()["body"]["contents"]
    assert any(c.get("type") == "button" for c in qbody)
    assert "footer" not in msgs[1].contents.to_dict()


def test_claim_assist_start_one_pack(api):
    main.handle_text_message(api, text_event("理賠協助"))
    assert_one_pack(api)


def test_same_event_second_send_suppressed(api):
    ev = text_event("主選單")
    main.handle_text_message(api, ev)
    main._send(api, ev, [TextMessage(text="第二包不該送")])
    assert_one_pack(api)


def test_dedupe_hint_one_pack(api, monkeypatch):
    monkeypatch.setattr(main.registry, "get_policy_file", lambda pid: None)
    monkeypatch.setattr(main, "ask_insurance_question_with_history",
                        lambda **kw: "回答")
    main.registry.set_user_policy("U1", "cathay_med_2025")
    main.handle_text_message(api, text_event("等待期幾天？"))
    main.handle_text_message(api, text_event("等待期幾天？"))
    assert len(api.replies) == 2
    assert all(len(r) == 1 for r in api.replies)
    assert "剛剛回答過了" in api.replies[1][0].text


# ---------------------------------------------------------------- 通知/破冰
def test_flywheel_grouped_one_push_per_recipient(monkeypatch):
    pushed = []

    class FakePushApi:
        def __init__(self, client):
            pass

        def push_message(self, req):
            pushed.append((req.to, req.messages))

    class FakeClient:
        def __init__(self, cfg):
            pass

        def __enter__(self):
            return None

        def __exit__(self, *a):
            return None

    monkeypatch.setattr(main, "MessagingApi", FakePushApi)
    monkeypatch.setattr(main, "ApiClient", FakeClient)
    main._run_flywheel_actions([
        {"type": "send_user", "to": "U1", "flex": {"kind": "r07_reactivation"},
         "text": "喚醒"},
        {"type": "send_user", "to": "U1", "flex": {"kind": "r04_travel"},
         "text": "旅平"},
    ])
    assert len(pushed) == 1 and len(pushed[0][1]) == 1  # 同一人一包


def test_flywheel_from_event_does_not_push_user(monkeypatch):
    pushed = []

    class FakePushApi:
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

    monkeypatch.setattr(main, "MessagingApi", FakePushApi)
    monkeypatch.setattr(main, "ApiClient", FakeClient)
    main._run_flywheel_actions(
        [{"type": "send_user", "to": "U1",
          "flex": {"kind": "r04_travel"}, "text": "旅平"}],
        from_event=True)
    assert pushed == []  # 同一輪已回覆，不主動連發


def test_coalesce_carousel_footer_moves_into_body():
    # carousel 等高：footer 釘底會在矮卡中間留空白，合併時移入 body
    out = coalesce_messages([build_insurance_main_menu(),
                             personal_query.build_clarify_card("保險怎麼買")])
    bubbles = out[0].contents.to_dict()["contents"]
    assert all("footer" not in b for b in bubbles)


def test_coalesce_keep_separate_card_not_in_carousel():
    from app import checkup_guide
    out = coalesce_messages([build_insurance_main_menu(),
                             checkup_guide.build_question_card()])
    assert len(out) == 2
    assert all(m.contents.to_dict()["type"] == "bubble" for m in out)
