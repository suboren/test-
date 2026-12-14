import base64
import hashlib
import hmac
import json
import os

from fastapi.testclient import TestClient

import app.main as main


def sign(body: str) -> str:
    secret = os.environ["LINE_CHANNEL_SECRET"].encode()
    return base64.b64encode(hmac.new(secret, body.encode(), hashlib.sha256).digest()).decode()


def test_missing_signature_returns_400():
    client = TestClient(main.app)
    assert client.post("/callback", content="{}").status_code == 400


def test_invalid_signature_returns_400():
    client = TestClient(main.app)
    r = client.post("/callback", content='{"events":[]}', headers={"X-Line-Signature": "bad"})
    assert r.status_code == 400


def test_valid_signature_returns_200_and_queues_events(monkeypatch):
    processed = []
    monkeypatch.setattr(main, "process_events", lambda events: processed.extend(events))

    body = json.dumps(
        {
            "destination": "Uxxx",
            "events": [
                {
                    "type": "message",
                    "mode": "active",
                    "timestamp": 1700000000000,
                    "webhookEventId": "01H000",
                    "deliveryContext": {"isRedelivery": False},
                    "replyToken": "token",
                    "source": {"type": "user", "userId": "U1"},
                    "message": {"id": "1", "type": "text", "text": "選單", "quoteToken": "q"},
                }
            ],
        }
    )
    client = TestClient(main.app)
    r = client.post("/callback", content=body, headers={"X-Line-Signature": sign(body)})
    assert r.status_code == 200
    assert r.text == "OK"
    assert len(processed) == 1


def test_line_verify_request_with_no_events():
    body = json.dumps({"destination": "Uxxx", "events": []})
    client = TestClient(main.app)
    r = client.post("/callback", content=body, headers={"X-Line-Signature": sign(body)})
    assert r.status_code == 200


def test_menus_build():
    from app.flex_menus import build_insurance_main_menu, build_policy_selector_menu

    build_insurance_main_menu()
    build_policy_selector_menu(main.registry.policies.values())
    many = [dict(p, policy_id=f"p{i}") for i, p in enumerate(list(main.registry.policies.values()) * 10)]
    build_policy_selector_menu(many)  # >8 份時自動改用 carousel
