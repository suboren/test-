import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from crawl_products import parse_links

def test_parse_links():
    html = '''<a href="/files/A.pdf">國泰人壽測試住院醫療保險</a>
    <a href="/files/B.pdf">其他文件</a>
    <a href="/page">國泰人壽非PDF連結</a>'''
    out = parse_links("https://example.com/list", html, "國泰人壽")
    assert len(out) == 1
    assert out[0]["raw_name"] == "國泰人壽測試住院醫療保險"
    assert out[0]["raw_text_or_pdf_path"] == "https://example.com/files/A.pdf"
