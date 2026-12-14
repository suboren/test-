import os

# 測試用假金鑰，必須在匯入 app.main 之前設定
os.environ.setdefault("GEMINI_API_KEY", "test-key")
os.environ.setdefault("LINE_CHANNEL_SECRET", "test-secret")
os.environ.setdefault("LINE_CHANNEL_ACCESS_TOKEN", "test-token")
os.environ["GOOGLE_SHEET_ID"] = ""
