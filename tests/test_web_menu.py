"""網頁選單頁測試：平板/電腦可用（LINE 圖文選單僅手機 App 顯示）。"""
from urllib.parse import quote

from fastapi.testclient import TestClient
from linebot.v3.messaging import FlexMessage, TextMessage
from linebot.v3.webhooks import (
    FollowEvent,
    MessageEvent,
    TextMessageContent,
    UserSource,
)

import app.main as main

EXPECTED_COMMANDS = ["保單健診", "理賠協助", "條款查詢", "同步保單", "找顧問", "主選單"]


def test_menu_page_returns_html_with_six_cards():
    client = TestClient(main.app)
    r = client.get("/menu")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert r.text.count('class="card"') == 6
    for command in EXPECTED_COMMANDS:
        assert command in r.text
        href = f"https://line.me/R/oaMessage/@335gqfcn/?{quote(command, safe='')}"
        assert href in r.text
    # 響應式：平板/電腦三欄、手機兩欄
    assert "repeat(3, 1fr)" in r.text
    assert "repeat(2, 1fr)" in r.text
    assert 'name="viewport"' in r.text


class FakeApi:
    def __init__(self, out):
        self.out = out

    def reply_message(self, req):
        self.out.append(req.messages)

    def push_message(self, req):
        self.out.append(req.messages)


def _text_event(text, user="U-web-menu"):
    return MessageEvent(
        type="message", mode="active", timestamp=0,
        webhook_event_id="web-menu-1",
        reply_token="token",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text,
                                   quote_token="q"),
    )


def test_main_menu_reply_includes_web_menu_link():
    out = []
    main.handle_text_message(FakeApi(out), _text_event("主選單"))
    messages = out[0]
    assert any(isinstance(m, FlexMessage) for m in messages)
    texts = [m.text for m in messages if isinstance(m, TextMessage)]
    assert any(main.WEB_MENU_URL in t for t in texts)
    assert main.WEB_MENU_URL == \
        "https://insurance-line-bot-awf53zwipa-de.a.run.app/menu"


def test_follow_welcome_includes_web_menu_link():
    out = []
    ev = FollowEvent(
        type="follow", mode="active", timestamp=0,
        webhook_event_id="web-menu-follow",
        reply_token="token",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id="U-web-menu-follow"),
        follow={"isUnblocked": False},
    )
    main.handle_follow(FakeApi(out), ev)
    texts = [m.text for m in out[0] if isinstance(m, TextMessage)]
    assert any(main.WEB_MENU_URL in t for t in texts)
