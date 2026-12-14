import base64
import hashlib
import hmac
import unittest

from app.line_client import verify_signature

SECRET = "test-channel-secret"
BODY = b'{"events":[]}'


def sign(body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


class VerifySignatureTest(unittest.TestCase):
    def test_valid_signature(self):
        self.assertTrue(verify_signature(BODY, sign(BODY, SECRET), SECRET))

    def test_wrong_secret_rejected(self):
        self.assertFalse(verify_signature(BODY, sign(BODY, "other"), SECRET))

    def test_tampered_body_rejected(self):
        self.assertFalse(
            verify_signature(b'{"events":[1]}', sign(BODY, SECRET), SECRET)
        )

    def test_empty_signature_or_secret_rejected(self):
        self.assertFalse(verify_signature(BODY, "", SECRET))
        self.assertFalse(verify_signature(BODY, sign(BODY, SECRET), ""))


if __name__ == "__main__":
    unittest.main()
