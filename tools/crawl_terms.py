#!/usr/bin/env python3
"""保險條款 PDF 自動爬蟲：從官方公開下載連結抓取並驗證條款 PDF。

用法：
  python tools/crawl_terms.py --check    # 只檢查來源狀態，不覆蓋
  python tools/crawl_terms.py --update   # 下載驗證，有變更才覆蓋並記錄版本

來源設定：data/terms_sources.json（policy_id、official_name、url、target、keywords）
版本記錄：data/terms_versions.json（下載日期、sha256、來源 URL、大小、頁數）

禮貌爬取：標示 UA、請求間隔、逾時與重試上限；只抓官方公開下載連結，
不繞過登入/付費牆。驗證失敗保留舊檔。
"""
from __future__ import annotations

import argparse
import subprocess
import hashlib
import json
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES_PATH = ROOT / "data" / "terms_sources.json"
VERSIONS_PATH = ROOT / "data" / "terms_versions.json"
USER_AGENT = "insurance-line-bot-terms-crawler/1.0 (official public terms PDF check)"
MIN_PDF_BYTES = 10_000
REQUEST_INTERVAL_SEC = 2.0
TIMEOUT_SEC = 30
MAX_RETRIES = 2


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_pdf(data: bytes, keywords: list[str]) -> dict:
    """驗證 PDF 檔頭、大小、文字可擷取與關鍵字。回傳 {ok, pages, error}。"""
    if not data.startswith(b"%PDF"):
        return {"ok": False, "pages": 0, "error": "not a PDF (missing %PDF header)"}
    if len(data) < MIN_PDF_BYTES:
        return {"ok": False, "pages": 0, "error": f"too small: {len(data)} bytes"}
    try:
        from io import BytesIO

        from pypdf import PdfReader

        reader = PdfReader(BytesIO(data))
        pages = len(reader.pages)
        text = "\n".join((p.extract_text() or "") for p in reader.pages[:3])
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "pages": 0, "error": f"pdf parse failed: {exc}"}
    if pages == 0:
        return {"ok": False, "pages": 0, "error": "no pages"}
    compact = "".join(text.split())
    missing = [k for k in keywords if "".join(k.split()) not in compact]
    if missing:
        return {"ok": False, "pages": pages, "error": f"keywords missing: {missing}"}
    return {"ok": True, "pages": pages, "error": ""}


def _fetch_urllib(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as resp:
        return resp.read()


def _fetch_curl(url: str) -> bytes:
    # 部分保險公司網站會中斷 urllib 的 TLS 連線；curl 為公開下載的備援路徑，
    # 同樣標示 UA、不繞過登入/付費牆。
    proc = subprocess.run(
        ["curl", "-fsSL", "--max-time", str(TIMEOUT_SEC), "-A", USER_AGENT, url],
        capture_output=True,
        timeout=TIMEOUT_SEC + 10,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip() or "curl failed")
    return proc.stdout


def _fetch_scrapling(url: str) -> bytes:
    # 第三層備援：Scrapling Fetcher 模擬瀏覽器 TLS 指紋，處理擋一般 HTTP
    # 客戶端的官方公開下載連結。選配依賴（tools/requirements-crawler.txt），
    # 未安裝時丟出 ImportError 由 fetch() 跳過；不解 CAPTCHA、不繞登入。
    from scrapling.fetchers import Fetcher

    resp = Fetcher.get(
        url,
        impersonate="chrome",
        timeout=TIMEOUT_SEC,
        headers={"User-Agent": USER_AGENT},
    )
    status = getattr(resp, "status", 200)
    if status and status >= 400:
        raise RuntimeError(f"scrapling HTTP {status}")
    body = getattr(resp, "body", None) or getattr(resp, "content", None)
    if not body:
        raise RuntimeError("scrapling empty response")
    return bytes(body)


def _fetchers():
    return (_fetch_urllib, _fetch_curl, _fetch_scrapling)


def fetch(url: str, retries: int = MAX_RETRIES) -> bytes:
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        for fetcher in _fetchers():
            try:
                return fetcher(url)
            except ImportError:
                continue  # 選配備援未安裝，跳過不視為抓取失敗
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
        if attempt < retries:
            time.sleep(REQUEST_INTERVAL_SEC * (attempt + 1))
    raise RuntimeError(f"fetch failed after {retries + 1} tries: {last_exc}")


def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def process_source(source: dict, update: bool, fetcher=fetch) -> dict:
    """處理單一來源。回傳狀態 dict；失敗保留舊檔。"""
    target = ROOT / source["target"]
    result = {"policy_id": source["policy_id"], "url": source["url"], "target": source["target"]}
    try:
        data = fetcher(source["url"])
    except Exception as exc:  # noqa: BLE001
        result.update(status="fetch_failed", error=str(exc))
        return result
    check = validate_pdf(data, source.get("keywords", []))
    if not check["ok"]:
        result.update(status="invalid", error=check["error"], pages=check["pages"])
        return result
    new_hash = sha256_hex(data)
    old_hash = sha256_hex(target.read_bytes()) if target.exists() else None
    result.update(pages=check["pages"], size=len(data), sha256=new_hash)
    if old_hash == new_hash:
        result["status"] = "unchanged"
        return result
    if not update:
        result["status"] = "changed_available" if old_hash else "missing_local"
        return result
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".pdf.tmp")
    tmp.write_bytes(data)
    tmp.replace(target)
    result["status"] = "updated" if old_hash else "downloaded"
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="只檢查不覆蓋")
    group.add_argument("--update", action="store_true", help="下載並更新有變更的條款")
    args = parser.parse_args(argv)

    sources = load_json(SOURCES_PATH, [])
    versions = load_json(VERSIONS_PATH, {})
    exit_code = 0
    for i, source in enumerate(sources):
        if i:
            time.sleep(REQUEST_INTERVAL_SEC)
        result = process_source(source, update=args.update)
        print(json.dumps(result, ensure_ascii=False))
        if result["status"] in ("fetch_failed", "invalid"):
            exit_code = 1
        if args.update and result["status"] in ("downloaded", "updated", "unchanged"):
            versions[result["policy_id"]] = {
                "official_name": source.get("official_name", ""),
                "url": result["url"],
                "target": result["target"],
                "sha256": result["sha256"],
                "size": result["size"],
                "pages": result["pages"],
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }
    if args.update:
        VERSIONS_PATH.write_text(
            json.dumps(versions, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
