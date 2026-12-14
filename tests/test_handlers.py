import unittest

from app.config import Settings
from app.handlers import BotHandler
from app.pdf_search import Chunk


class FakeSheets:
    def __init__(self):
        self.rows = []

    def append_row(self, values):
        self.rows.append(values)
        return True


def make_handler(chunks=None, sheets=None):
    replies = []
    handler = BotHandler(
        Settings(),
        sheets=sheets,
        reply_sender=lambda token, msgs: replies.append((token, msgs)),
        chunks_provider=lambda: chunks or [],
    )
    return handler, replies


def text_event(text, user="U1234567890"):
    return {
        "type": "message",
        "replyToken": "reply-token",
        "source": {"userId": user},
        "message": {"type": "text", "text": text},
    }


def last_reply(replies):
    return replies[-1][1][0]["text"]


class HandlerTest(unittest.TestCase):
    def test_help_menu(self):
        handler, replies = make_handler()
        handler.handle_events([text_event("幫助")])
        self.assertIn("條款查詢", last_reply(replies))
        self.assertIn("保單健診", last_reply(replies))

    def test_follow_sends_menu(self):
        handler, replies = make_handler()
        handler.handle_events(
            [{"type": "follow", "replyToken": "t", "source": {"userId": "U1"}}]
        )
        self.assertIn("保險小幫手", last_reply(replies))

    def test_search_without_pdfs_graceful(self):
        handler, replies = make_handler(chunks=[])
        handler.handle_events([text_event("查詢 住院")])
        self.assertIn("還沒有上傳", last_reply(replies))

    def test_search_with_chunks(self):
        chunks = [Chunk("medical.pdf", 3, "住院醫療保險金給付規定如下。")]
        handler, replies = make_handler(chunks=chunks)
        handler.handle_events([text_event("住院")])
        self.assertIn("medical.pdf", last_reply(replies))

    def test_health_check_flow_without_sheets(self):
        handler, replies = make_handler()
        handler.handle_events([text_event("保單健診")])
        self.assertIn("第 1 題", last_reply(replies))
        for answer in ["30-39 歲", "醫療險", "住院醫療", "3000 元"]:
            handler.handle_events([text_event(answer)])
        summary = last_reply(replies)
        self.assertIn("資料已收集完成", summary)
        self.assertIn("試算表尚未設定", summary)

    def test_health_check_writes_to_sheets_when_configured(self):
        sheets = FakeSheets()
        handler, replies = make_handler(sheets=sheets)
        handler.handle_events([text_event("保單健診")])
        for answer in ["40-49 歲", "無", "重大疾病", "5000 元"]:
            handler.handle_events([text_event(answer)])
        self.assertEqual(len(sheets.rows), 1)
        self.assertEqual(sheets.rows[0][0], "保單健診")
        # user ID 必須遮罩，不得寫入完整 ID
        self.assertNotIn("U1234567890", str(sheets.rows[0]))
        self.assertIn("已寫入", last_reply(replies))

    def test_health_check_cancel(self):
        handler, replies = make_handler()
        handler.handle_events([text_event("保單健診")])
        handler.handle_events([text_event("取消")])
        self.assertIn("已取消", last_reply(replies))

    def test_image_without_sheets_graceful(self):
        handler, replies = make_handler()
        handler.handle_events(
            [
                {
                    "type": "message",
                    "replyToken": "t",
                    "source": {"userId": "U1234567890"},
                    "message": {"type": "image", "id": "msg-1"},
                }
            ]
        )
        self.assertIn("已收到保單照片", last_reply(replies))
        self.assertIn("尚未設定", last_reply(replies))

    def test_image_writes_metadata_row_when_sheets_configured(self):
        sheets = FakeSheets()
        handler, replies = make_handler(sheets=sheets)
        handler.handle_events(
            [
                {
                    "type": "message",
                    "replyToken": "t",
                    "source": {"userId": "U1234567890"},
                    "message": {"type": "image", "id": "msg-1"},
                }
            ]
        )
        self.assertEqual(sheets.rows[0][0], "照片建檔")
        self.assertEqual(sheets.rows[0][3], "msg-1")
        self.assertIn("已寫入", last_reply(replies))


if __name__ == "__main__":
    unittest.main()
