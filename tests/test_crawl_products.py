import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from crawl_products import merge_records, parse_fubon_terms, parse_links

def test_parse_links():
    html = '''<a href="/files/A.pdf">國泰人壽測試住院醫療保險</a>
    <a href="/files/B.pdf">其他文件</a>
    <a href="/page">國泰人壽非PDF連結</a>'''
    out = parse_links("https://example.com/list", html, "國泰人壽")
    assert len(out) == 1
    assert out[0]["raw_name"] == "國泰人壽測試住院醫療保險"
    assert out[0]["raw_text_or_pdf_path"] == "https://example.com/files/A.pdf"


def test_parse_fubon_terms_only_contract_section():
    # 最小 Nuxt/devalue payload：dict/list 內數字是 payload index 參照。
    root = {
        "data": {"node": {"data": {"contentLists": [
            {"sortOrder": 20, "templateJson": {"blockTitleId": "terms-id", "block1s": [{
                "fileName": "富邦人壽測試住院醫療健康保險附約",
                "hookedProductCode": ["ABC"], "fileId": 123,
                "fileUrl": "/publish/407/20260101/template/terms.pdf"}]}},
            {"sortOrder": 10, "templateJson": {"blockTitleId": "other-id", "block1s": [{
                "fileName": "富邦人壽測試商品說明書",
                "hookedProductCode": [], "fileId": 999,
                "fileUrl": "/publish/407/20260101/template/manual.pdf"}]}},
        ]}}},
        "state": {"current": {"blockTitle": [
            {"id": "terms-id", "title": "契約條款"},
            {"id": "other-id", "title": "保險商品說明書"},
        ]}},
    }
    payload = [["ShallowReactive", 1]]

    def encode(value):
        index = len(payload)
        payload.append(None)
        if isinstance(value, dict):
            payload[index] = {k: encode(v) for k, v in value.items()}
        elif isinstance(value, list):
            payload[index] = [encode(v) for v in value]
        else:
            payload[index] = value
        return index

    encode(root)
    html = ('<script type="application/json" id="__NUXT_DATA__">'
            + json.dumps(payload, ensure_ascii=False) + "</script>")
    out = parse_fubon_terms("https://www.fubon.com/life/investor/public-info1?c=commodity", html)
    assert len(out) == 1
    assert out[0]["raw_name"] == "富邦人壽測試住院醫療健康保險附約"
    assert out[0]["product_code"] == "ABC"
    assert out[0]["source_section"] == "契約條款"
    assert out[0]["raw_text_or_pdf_path"].startswith(
        "https://www.fubon.com/life/api/v1/files/123/open/")
    assert out[0]["raw_text_or_pdf_path"].endswith(".pdf")


def test_merge_records_retains_unrefreshed_insurer():
    existing = [
        {"insurer": "國泰人壽", "raw_name": "國泰舊商品", "raw_text_or_pdf_path": "https://example.com/a.pdf"},
        {"insurer": "富邦人壽", "raw_name": "富邦舊商品", "raw_text_or_pdf_path": "https://example.com/b.pdf"},
    ]
    new = [
        {"insurer": "富邦人壽", "raw_name": "富邦新商品", "raw_text_or_pdf_path": "https://example.com/c.pdf"},
    ]
    merged = merge_records(existing, new)
    assert [r["raw_name"] for r in merged] == ["國泰舊商品", "富邦新商品"]
    limited = merge_records(existing, new, limit=1)
    assert [r["raw_name"] for r in limited] == ["國泰舊商品", "富邦舊商品", "富邦新商品"]
