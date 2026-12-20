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

EXPECTED_QR_DATA = ["act=menu_checkup", "act=menu_claim_calc",
                    "act=menu_product_cmp", "act=menu_advisor"]
EXPECTED_QR_DISPLAY = ["保單健診", "理賠試算", "商品比較", "找顧問"]
EXPECTED_RICH_MENU_TEXTS = ["保單健診", "理賠試算", "商品比較",
                            "我的保單", "理賠指南", "找顧問"]  # V2.1 六格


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
    return [item.action.data for item in qr.items]


# ---------------------------------------------------------------- Quick Reply 結構
def test_quick_reply_structure():
    qr = build_quick_reply()
    assert [item.action.data for item in qr.items] == EXPECTED_QR_DATA
    assert [item.action.display_text for item in qr.items] == EXPECTED_QR_DISPLAY
    for item in qr.items:
        assert item.action.type == "postback"
        assert len(item.action.label) <= 20  # LINE Quick Reply label 上限
    assert [f"act={a}" for _label, a in QUICK_REPLY_ITEMS] == EXPECTED_QR_DATA


def test_attach_quick_reply_only_last_message():
    msgs = attach_quick_reply([TextMessage(text="a"), TextMessage(text="b")])
    assert getattr(msgs[0], "quick_reply", None) is None
    assert qr_texts(msgs[1]) == EXPECTED_QR_DATA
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
        "act=menu_checkup",            # 保單健診（V2.1 canonical）
        "act=menu_claim_calc",         # 理賠試算
        "act=menu_product_cmp",        # 商品比較
        "act=menu_my_policies",        # 我的保單
        "act=menu_claim_guide",        # 理賠指南
        "act=menu_advisor",            # 找顧問
        "act=menu_clauses",            # 條款查詢
        "action=start_planning",       # 保單規劃（保留）
        "action=premium_checkup",      # 保費體檢（保留）
        "action=family_menu",          # 家庭保單（保留）
        "action=edu_menu",             # 為什麼需要保險
        "action=sync_policies",        # 同步
        "action=register_agent",       # 顧問註冊
        "action=my_referral",          # 我的推薦碼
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
    # 一輪一包：主選單卡含網頁選單連結（平板/電腦用），QR 附在同一則
    assert len(sent[0]) == 1 and isinstance(sent[0][0], FlexMessage)
    assert main.WEB_MENU_URL in str(sent[0][0].to_dict())
    assert qr_texts(sent[0][-1]) == EXPECTED_QR_DATA


def test_follow_welcome_has_quick_reply(sent):
    ev = FollowEvent(
        type="follow", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="dummy", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id="U1"),
        follow={"isUnblocked": False},
    )
    run(sent, ev)
    assert qr_texts(sent[0][-1]) == EXPECTED_QR_DATA


def test_terms_query_text_and_postback(sent):
    run(sent, text_event("條款查詢"))            # 打字
    run(sent, postback_event("action=terms_query"))  # 點選
    for msgs in sent:
        assert isinstance(msgs[-1], FlexMessage)  # 保單選擇器
        assert qr_texts(msgs[-1]) == EXPECTED_QR_DATA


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
    assert qr_texts(sent[1][-1]) == EXPECTED_QR_DATA


def test_checkup_reply_has_quick_reply(sent, monkeypatch):
    summary = SimpleNamespace(matched_rows=1)
    monkeypatch.setattr(main, "_load_checkup_summary", lambda uid: (summary, None))
    monkeypatch.setattr(main, "build_checkup_chart_card",
                        lambda s: TextMessage(text="圖表"))
    run(sent, text_event("保單健診"))
    assert qr_texts(sent[0][-1]) == EXPECTED_QR_DATA


def test_menu_postback_actions(sent, monkeypatch):
    # 同步/註冊/推薦碼 postback 走與打字相同邏輯（DB 未啟用時優雅回覆）
    run(sent, postback_event("action=sync_policies"))
    run(sent, postback_event("action=register_agent"))
    run(sent, postback_event("action=my_referral"))
    assert all(msgs and isinstance(msgs[0], TextMessage) for msgs in sent)
    # 清除記憶 postback 附 Quick Reply
    run(sent, postback_event("action=clear_memory"))
    assert "清除" in sent[-1][0].text
    assert qr_texts(sent[-1][-1]) == EXPECTED_QR_DATA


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
    assert payload["name"] == "main-richmenu-v2.1"
    assert payload["chatBarText"] == "功能選單"
    areas = payload["areas"]
    assert len(areas) == 6
    assert [a["action"]["label"] for a in areas] == EXPECTED_RICH_MENU_TEXTS
    assert [a["action"]["displayText"] for a in areas] == EXPECTED_RICH_MENU_TEXTS
    assert [a["action"]["data"] for a in areas] == [
        "act=menu_checkup", "act=menu_claim_calc", "act=menu_product_cmp",
        "act=menu_my_policies", "act=menu_claim_guide", "act=menu_advisor"]
    # bounds 完整覆蓋畫布、不重疊
    total = sum(a["bounds"]["width"] * a["bounds"]["height"] for a in areas)
    assert total == 2500 * 1686
    for a in areas:
        b = a["bounds"]
        assert 0 <= b["x"] and b["x"] + b["width"] <= 2500
        assert 0 <= b["y"] and b["y"] + b["height"] <= 1686
        assert a["action"]["type"] == "postback"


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

    state = {"default": "old-default"}

    def fake_api(token, method, url, body=None, content_type="application/json"):
        calls.append((method, url, content_type))
        if url.endswith("/v2/bot/richmenu/validate") and method == "POST":
            return {}
        if url.endswith("/v2/bot/richmenu") and method == "POST":
            return {"richMenuId": "richmenu-test"}
        if url.endswith("/v2/bot/user/all/richmenu/richmenu-test") and method == "POST":
            state["default"] = "richmenu-test"
            return {}
        if url.endswith("/v2/bot/user/all/richmenu") and method == "GET":
            return {"richMenuId": state["default"]}
        if url.endswith("/v2/bot/richmenu/list"):
            return {"richmenus": [
                {"richMenuId": "old", "name": mod.MENU_NAME},
                {"richMenuId": "old-default", "name": mod.MENU_NAME},
                {"richMenuId": "richmenu-test", "name": mod.MENU_NAME}]}
        return {}

    monkeypatch.setattr(mod, "_api", fake_api)
    rid = mod.setup("dummy-token", mod.generate_image(), replace=True)
    assert rid == "richmenu-test"
    urls = [(m, u) for m, u, _ct in calls]
    # validate 必須在 create 之前；replace 只刪同名舊選單，保留舊 default 回滾
    assert urls.index(("POST", "https://api.line.me/v2/bot/richmenu/validate")) < \
        urls.index(("POST", "https://api.line.me/v2/bot/richmenu"))
    assert ("DELETE", "https://api.line.me/v2/bot/richmenu/old") in urls
    assert ("DELETE", "https://api.line.me/v2/bot/richmenu/old-default") not in urls
    assert ("POST", "https://api-data.line.me/v2/bot/richmenu/richmenu-test/content") in urls
    assert ("POST", "https://api.line.me/v2/bot/user/all/richmenu/richmenu-test") in urls
