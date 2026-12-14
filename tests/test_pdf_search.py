import unittest

from app.pdf_search import Chunk, format_results, search, tokenize

CHUNKS = [
    Chunk(
        source="medical.pdf",
        page=3,
        text="被保險人因疾病住院診療時，本公司依約定給付住院醫療保險金，每日住院給付金額依保單所載為準。",
    ),
    Chunk(
        source="medical.pdf",
        page=7,
        text="下列情形不負給付責任：被保險人故意行為、犯罪行為所致之傷害，屬除外責任範圍。",
    ),
    Chunk(
        source="life.pdf",
        page=2,
        text="本契約等待期間為九十日，等待期間內發生之疾病不予給付。",
    ),
]


class TokenizeTest(unittest.TestCase):
    def test_chinese_bigrams(self):
        tokens = tokenize("住院醫療")
        self.assertIn("住院", tokens)
        self.assertIn("院醫", tokens)
        self.assertIn("醫療", tokens)

    def test_ascii_words_lowercased(self):
        self.assertIn("line", tokenize("LINE Bot"))


class SearchTest(unittest.TestCase):
    def test_finds_hospitalization_chunk_first(self):
        results = search("住院給付", CHUNKS)
        self.assertTrue(results)
        self.assertEqual(results[0][0].page, 3)
        self.assertEqual(results[0][0].source, "medical.pdf")

    def test_finds_waiting_period(self):
        results = search("等待期間多久", CHUNKS)
        self.assertTrue(results)
        self.assertEqual(results[0][0].source, "life.pdf")

    def test_no_match_returns_empty(self):
        self.assertEqual(search("火星旅遊", CHUNKS), [])

    def test_format_includes_source_and_page(self):
        text = format_results("住院", search("住院", CHUNKS))
        self.assertIn("medical.pdf", text)
        self.assertIn("第 3 頁", text)


if __name__ == "__main__":
    unittest.main()
