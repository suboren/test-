import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("crawl_terms", ROOT / "tools" / "crawl_terms.py")
crawl = importlib.util.module_from_spec(spec)
sys.modules["crawl_terms"] = crawl
spec.loader.exec_module(crawl)

REAL_PDF = (ROOT / "data" / "pdfs" / "XDD_1_CT.pdf").read_bytes()


def test_validate_rejects_non_pdf():
    r = crawl.validate_pdf(b"<html>not pdf</html>" * 1000, [])
    assert not r["ok"] and "not a PDF" in r["error"]


def test_validate_rejects_too_small():
    r = crawl.validate_pdf(b"%PDF-1.7 tiny", [])
    assert not r["ok"] and "too small" in r["error"]


def test_validate_real_pdf_with_keyword():
    r = crawl.validate_pdf(REAL_PDF, ["Go實在門診手術"])
    assert r["ok"] and r["pages"] == 11


def test_validate_missing_keyword():
    r = crawl.validate_pdf(REAL_PDF, ["不存在的商品名XYZ"])
    assert not r["ok"] and "keywords missing" in r["error"]


def _source(tmp_path, monkeypatch):
    monkeypatch.setattr(crawl, "ROOT", tmp_path)
    return {
        "policy_id": "test_2025",
        "url": "https://example.com/terms.pdf",
        "target": "data/pdfs/test.pdf",
        "keywords": ["Go實在門診手術"],
    }


def test_process_download_then_unchanged(tmp_path, monkeypatch):
    src = _source(tmp_path, monkeypatch)
    r1 = crawl.process_source(src, update=True, fetcher=lambda url: REAL_PDF)
    assert r1["status"] == "downloaded"
    assert (tmp_path / "data/pdfs/test.pdf").read_bytes() == REAL_PDF
    r2 = crawl.process_source(src, update=True, fetcher=lambda url: REAL_PDF)
    assert r2["status"] == "unchanged"
    r3 = crawl.process_source(src, update=False, fetcher=lambda url: REAL_PDF)
    assert r3["status"] == "unchanged"


def test_process_check_reports_missing_without_writing(tmp_path, monkeypatch):
    src = _source(tmp_path, monkeypatch)
    r = crawl.process_source(src, update=False, fetcher=lambda url: REAL_PDF)
    assert r["status"] == "missing_local"
    assert not (tmp_path / "data/pdfs/test.pdf").exists()


def test_process_fetch_failure_keeps_old_file(tmp_path, monkeypatch):
    src = _source(tmp_path, monkeypatch)
    crawl.process_source(src, update=True, fetcher=lambda url: REAL_PDF)

    def boom(url):
        raise RuntimeError("network down")

    r = crawl.process_source(src, update=True, fetcher=boom)
    assert r["status"] == "fetch_failed"
    assert (tmp_path / "data/pdfs/test.pdf").read_bytes() == REAL_PDF


def test_process_invalid_pdf_keeps_old_file(tmp_path, monkeypatch):
    src = _source(tmp_path, monkeypatch)
    crawl.process_source(src, update=True, fetcher=lambda url: REAL_PDF)
    r = crawl.process_source(src, update=True, fetcher=lambda url: b"not a pdf" * 5000)
    assert r["status"] == "invalid"
    assert (tmp_path / "data/pdfs/test.pdf").read_bytes() == REAL_PDF


def test_fetch_order_urllib_curl_scrapling(monkeypatch):
    calls = []

    def fail(name):
        def _f(url):
            calls.append(name)
            raise RuntimeError(name + " down")
        return _f

    def ok(url):
        calls.append("scrapling")
        return REAL_PDF

    monkeypatch.setattr(crawl, "_fetch_urllib", fail("urllib"))
    monkeypatch.setattr(crawl, "_fetch_curl", fail("curl"))
    monkeypatch.setattr(crawl, "_fetch_scrapling", ok)
    monkeypatch.setattr(crawl.time, "sleep", lambda s: None)
    assert crawl.fetch("https://example.com/x.pdf", retries=0) == REAL_PDF
    assert calls == ["urllib", "curl", "scrapling"]


def test_fetch_scrapling_missing_degrades(monkeypatch):
    def fail(url):
        raise RuntimeError("network down")

    def missing(url):
        raise ImportError("No module named scrapling")

    monkeypatch.setattr(crawl, "_fetch_urllib", fail)
    monkeypatch.setattr(crawl, "_fetch_curl", fail)
    monkeypatch.setattr(crawl, "_fetch_scrapling", missing)
    monkeypatch.setattr(crawl.time, "sleep", lambda s: None)
    try:
        crawl.fetch("https://example.com/x.pdf", retries=0)
        raise AssertionError("should raise")
    except RuntimeError as exc:
        # 未安裝的 ImportError 不應蓋掉真正的網路錯誤
        assert "network down" in str(exc)


def test_fetch_first_success_short_circuits(monkeypatch):
    calls = []
    monkeypatch.setattr(crawl, "_fetch_urllib", lambda url: calls.append("urllib") or REAL_PDF)
    monkeypatch.setattr(crawl, "_fetch_curl", lambda url: calls.append("curl"))
    monkeypatch.setattr(crawl, "_fetch_scrapling", lambda url: calls.append("scrapling"))
    assert crawl.fetch("https://example.com/x.pdf", retries=0) == REAL_PDF
    assert calls == ["urllib"]
