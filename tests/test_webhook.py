import base64
import hashlib
import hmac
import json
import unittest

from app.config import Settings
from app.handlers import BotHandler
from app.main import create_app

try:
    from fastapi.testclient import TestClient

    HAS_TESTCLIENT = True
except Exception:  # noqa: BLE001 - httpx 未安裝時跳過 HTTP 層測試
    HAS_TESTCLIENT = False

SECRET = "test-channel-secret"


def sign(body: bytes) -> str:
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


@unittest.skipUnless(HAS_TESTCLIENT, "httpx/TestClient 不可用，略過 HTTP 測試")
class WebhookTest(unittest.TestCase):
    def setUp(self):
        self.replies = []
        settings = Settings(line_channel_secret=SECRET)
        handler = BotHandler(
            settings,
            reply_sender=lambda token, msgs: self.replies.append((token, msgs)),
            chunks_provider=lambda: [],
        )
        self.client = TestClient(create_app(settings, handler))

    def test_healthz(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_root(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["service"], "insurance-line-bot")

    def test_webhook_rejects_bad_signature(self):
        body = json.dumps({"events": []}).encode()
        response = self.client.post(
            "/webhook",
            content=body,
            headers={"X-Line-Signature": "invalid"},
        )
        self.assertEqual(response.status_code, 400)

    def test_webhook_accepts_valid_signature_and_replies(self):
        payload = {
            "events": [
                {
                    "type": "message",
                    "replyToken": "tok",
                    "source": {"userId": "U123"},
                    "message": {"type": "text", "text": "幫助"},
                }
            ]
        }
        body = json.dumps(payload).encode()
        response = self.client.post(
            "/webhook",
            content=body,
            headers={"X-Line-Signature": sign(body)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.replies), 1)


if __name__ == "__main__":
    unittest.main()
