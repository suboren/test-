import os

import pytest

# 測試用假金鑰，必須在匯入 app.main 之前設定
os.environ.setdefault("GEMINI_API_KEY", "test-key")
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")
os.environ["GOOGLE_SHEET_ID"] = ""

# 既有流程測試的常用用戶視為已同意隱私告知（同意攔截本身在
# test_compliance.py 用全新用戶 id 驗證）
PRE_CONSENTED_USERS = ("U1", "U2", "U8", "U9", "A1")


@pytest.fixture(autouse=True)
def _pre_consent_test_users():
    import app.main as main

    with main._consent_lock:
        main._consent_memory.update(PRE_CONSENTED_USERS)
    yield
