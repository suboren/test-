"""雙模式選單測試：Quick Reply 快捷按鈕、主選單完整性、Rich Menu payload/圖片。"""
import importlib.util
import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage, TextMessage
from linebot.v3.webhooks import (
    FollowEvent,
    MessageEvent,
    PostbackContent,
    PostbackEvent,
    TextMessageContent,
    UserSource,
)

import app.main as main
from app.flex_menus import QUICK_REPLY_ITEMS, attach_quick_reply, build_insurance_main_menu, build_quick_reply

EXPECTED_QR_TEXTS = ["保單健診", "理賠協助", "保單規劃", "主選單"]
EXPECTED_RICH_MENU_TEXTS = ["保單健診", "理賠預審", "條款查詢", "同步保單", "找顧問", "主選單"]  # Rich Menu 6 格不變


@pytest.fixture
def sent(monkeypatch):
    out = []
    # 不攔截 _send 本身，讓 quick_reply 附掛邏輯真的跑；只攔截底層 API
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(main.registry, "get_policy_file", lambda pid: None)
    monkeypatch.setattr(main.registry, "_llm_route", lambda q, c: None)
    monkeypatch.setattr(
        main, "ask_insurance_question_with_history", lambda **kw: f"回答：{kw['question']}"
    )
    main.memory_manager.clear("U1")
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main.registry._user_active_policy.clear()
    main.pending_contacts.discard("U1")
    return out


class FakeApi:
    def __init__(self, out):
        self.out = out

    def reply_message(self, req):
        self.out.append(req.messages)

    def push_message(self, req):
        self.out.append(req.messages)


_seq = [1000]


def _eid():
    _seq[0] += 1
    return f"qr{_seq[0]}"


def text_event(text, user="U1"):
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="dummy",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text, quote_token="dummy"),
    )


def postback_event(data, user="U1"):
    return PostbackEvent(
        type="postback", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="dummy",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data),
    )


def run(sent, event):
    main._dispatch(FakeApi(sent), SimpleNamespace(get_message_content=lambda message_id: b"img"), event)


def qr_texts(message):
    qr = getattr(message, "quick_reply", None)
    assert qr is not None, "最後一則訊息應附 Quick Reply"
    return [item.action.text for item in qr.items]


# ---------------------------------------------------------------- Quick Reply 結構
def test_quick_reply_structure():
    qr = build_quick_reply()
    assert [item.action.text for item in qr.items] == EXPECTED_QR_TEXTS
    for item in qr.items:
        assert item.action.type == "message"
        assert len(item.action.label) <= 20  # LINE Quick Reply label 上限
    assert [t for _label, t in QUICK_REPLY_ITEMS] == EXPECTED_QR_TEXTS


def test_attach_quick_reply_only_last_message():
    msgs = attach_quick_reply([TextMessage(text="a"), TextMessage(text="b")])
    assert getattr(msgs[0], "quick_reply", None) is None
    assert qr_texts(msgs[1]) == EXPECTED_QR_TEXTS
    assert attach_quick_reply([]) == []


# ---------------------------------------------------------------- 主選單完整性
def _collect_actions(node, acc):
    if isinstance(node, dict):
        if node.get("type") == "button" and "action" in node:
            acc.append(node["action"])
        for v in node.values():
            _collect_actions(v, acc)
    elif isinstance(node, list):
        for v in node:
            _collect_actions(v, acc)


def test_main_menu_buttons_complete():
    menu = build_insurance_main_menu()
    actions = []
    _collect_actions(menu.to_dict(), actions)
    postback_data = {a["data"] for a in actions if a["type"] == "postback"}
    expected = {
        "action=run_policy_checkup",   # 健診
        "action=start_claim_assist",   # 理賠協助
        "action=terms_query",          # 條款
        "action=product_categories",   # 商品查詢/比較
        "action=start_planning",       # 保單規劃
        "action=edu_menu",             # 為什麼需要保險
        "action=sync_policies",        # 同步
        "action=register_agent",       # 顧問註冊
        "action=my_referral",          # 我的推薦碼
        "action=contact_advisor",      # 找顧問
        "action=clear_memory",         # 清除記憶
    }
    assert expected <= postback_data
    # 每個 postback 按鈕都有 displayText；message 按鈕有 text（點選即顯示）
    for a in actions:
        if a["type"] == "postback":
            assert a.get("displayText"), a
        elif a["type"] == "message":
            assert a.get("text"), a


# ---------------------------------------------------------------- 雙模式：點選與打字
def test_menu_reply_has_quick_reply(sent):
    run(sent, text_event("主選單"))
    # 主選單 Flex + 網頁選單連結文字（平板/電腦用），QR 附在最後一則
    assert any(isinstance(m, FlexMessage) for m in sent[0])
    assert isinstance(sent[0][-1], TextMessage)
    assert main.WEB_MENU_URL in sent[0][-1].text
    assert qr_texts(sent[0][-1]) == EXPECTED_QR_TEXTS


def test_follow_welcome_has_quick_reply(sent):
    ev = FollowEvent(
        type="follow", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="dummy", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id="U1"),
        follow={"isUnblocked": False},
    )
    run(sent, ev)
    assert qr_texts(sent[0][-1]) == EXPECTED_QR_TEXTS


def test_terms_query_text_and_postback(sent):
    run(sent, text_event("條款查詢"))            # 打字
    run(sent, postback_event("action=terms_query"))  # 點選
    for msgs in sent:
        assert isinstance(msgs[-1], FlexMessage)  # 保單選擇器
        assert qr_texts(msgs[-1]) == EXPECTED_QR_TEXTS


def test_contact_advisor_text(sent):
    run(sent, text_event("找顧問"))
    assert "方便聯繫的時段" in sent[0][0].text
    # 接著打字回覆時段照常登記（不被按鈕攔截）
    run(sent, text_event("平日晚上"))
    assert "已收到" in sent[1][0].text


def test_terms_answer_has_quick_reply_and_typing_still_works(sent):
    run(sent, postback_event("action=select_policy&policy_id=cathay_med_2025"))
    run(sent, text_event("等待期幾天？"))  # 自由打字提問
    assert sent[1][0].text.startswith("📌 查詢依據")
    assert qr_texts(sent[1][-1]) == EXPECTED_QR_TEXTS


def test_checkup_reply_has_quick_reply(sent, monkeypatch):
    summary = SimpleNamespace(matched_rows=1)
    monkeypatch.setattr(main, "_load_checkup_summary", lambda uid: (summary, None))
    monkeypatch.setattr(main, "build_checkup_chart_card",
                        lambda s: TextMessage(text="圖表"))
    monkeypatch.setattr(main, "_submit_background", lambda fn, *a: None)
    run(sent, text_event("保單健診"))
    assert qr_texts(sent[0][-1]) == EXPECTED_QR_TEXTS


def test_menu_postback_actions(sent, monkeypatch):
    # 同步/註冊/推薦碼 postback 走與打字相同邏輯（DB 未啟用時優雅回覆）
    run(sent, postback_event("action=sync_policies"))
    run(sent, postback_event("action=register_agent"))
    run(sent, postback_event("action=my_referral"))
    assert all(msgs and isinstance(msgs[0], TextMessage) for msgs in sent)
    # 清除記憶 postback 附 Quick Reply
    run(sent, postback_event("action=clear_memory"))
    assert "清除" in sent[-1][0].text
    assert qr_texts(sent[-1][-1]) == EXPECTED_QR_TEXTS


# ---------------------------------------------------------------- Rich Menu
def _load_rich_menu_module():
    path = Path(__file__).resolve().parent.parent / "tools" / "setup_rich_menu.py"
    spec = importlib.util.spec_from_file_location("setup_rich_menu", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_rich_menu_payload():
    mod = _load_rich_menu_module()
    payload = mod.build_rich_menu_payload()
    assert payload["size"] == {"width": 2500, "height": 1686}
    assert payload["selected"] is True
    assert payload["chatBarText"]
    areas = payload["areas"]
    assert len(areas) == 6
    assert [a["action"]["text"] for a in areas] == EXPECTED_RICH_MENU_TEXTS
    # bounds 完整覆蓋畫布、不重疊
    total = sum(a["bounds"]["width"] * a["bounds"]["height"] for a in areas)
    assert total == 2500 * 1686
    for a in areas:
        b = a["bounds"]
        assert 0 <= b["x"] and b["x"] + b["width"] <= 2500
        assert 0 <= b["y"] and b["y"] + b["height"] <= 1686
        assert a["action"]["type"] == "message"


def test_rich_menu_image():
    mod = _load_rich_menu_module()
    png = mod.generate_image()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    from PIL import Image
    img = Image.open(io.BytesIO(png))
    assert img.size == (2500, 1686)
    assert len(png) < 1024 * 1024  # LINE rich menu 圖片上限 1MB


def test_rich_menu_setup_mock(monkeypatch):
    mod = _load_rich_menu_module()
    calls = []

    def fake_api(token, method, url, body=None, content_type="application/json"):
        calls.append((method, url, content_type))
        if url.endswith("/v2/bot/richmenu") and method == "POST":
            return {"richMenuId": "richmenu-test"}
        if url.endswith("/v2/bot/richmenu/list"):
            return {"richmenus": [{"richMenuId": "old", "name": mod.MENU_NAME}]}
        return {}

    monkeypatch.setattr(mod, "_api", fake_api)
    rid = mod.setup("dummy-token", b"png-bytes", replace=True)
    assert rid == "richmenu-test"
    urls = [(m, u) for m, u, _ct in calls]
    assert ("DELETE", "https://api.line.me/v2/bot/richmenu/old") in urls
    assert ("POST", "https://api-data.line.me/v2/bot/richmenu/richmenu-test/content") in urls
    assert ("POST", "https://api.line.me/v2/bot/user/all/richmenu/richmenu-test") in urls
