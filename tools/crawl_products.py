#!/usr/bin/env python3
"""富邦/國泰公開商品清單爬蟲：抓官方資訊公開頁的商品條款連結，
輸出 JSON 供 tools/import_products.py 匯入 product_pipeline。

只抓官方公開頁，不繞登入/付費牆/CAPTCHA；標示 UA、請求間隔。
用法：
  python tools/crawl_products.py --check            # 只驗證來源可抓、印筆數
  python tools/crawl_products.py --out data/crawled_products.json [--limit N]
"""
from __future__ import annotations
import argparse, html, json, re, subprocess, sys, time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, unquote

ROOT = Path(__file__).resolve().parent.parent
USER_AGENT = "insurance-line-bot-product-crawler/1.0 (official public product list; contact: bot maintainer)"
INTERVAL = 1.0
TIMEOUT = 30

SOURCES = [
    {"insurer": "國泰人壽", "name_prefix": "國泰人壽",
     "pages": ["https://www.cathaylife.com.tw/official/laws-policies/public-info/info-insurance"]},
    {"insurer": "富邦人壽", "name_prefix": "富邦人壽",
     "pages": ["https://www.fubon.com/life/",
               "https://www.fubon.com/life/about/public-info",
               "https://www.fubon.com/life/disclosure"]},
]

def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        proc = subprocess.run(["curl", "-fsSL", "--max-time", str(TIMEOUT), "-A", USER_AGENT, url],
                              capture_output=True, timeout=TIMEOUT + 10)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip()[:200] or "curl failed")
        return proc.stdout.decode("utf-8", "replace")

def parse_links(page_url: str, text: str, prefix: str) -> list[dict]:
    out, seen = [], set()
    for href, inner in re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', text, re.S | re.I):
        name = html.unescape(re.sub(r"<[^>]+>", "", inner)).strip()
        name = re.sub(r"\s+", "", name)
        if prefix not in name or len(name) < len(prefix) + 4:
            continue
        url = urljoin(page_url, html.unescape(href))
        if not url.lower().split("?")[0].endswith(".pdf"):
            continue
        if (name, url) in seen:
            continue
        seen.add((name, url))
        out.append({"raw_name": name, "raw_source_url": page_url,
                    "raw_text_or_pdf_path": url})
    return out

def crawl(limit: int | None = None) -> tuple[list[dict], list[str]]:
    records, errors = [], []
    now = datetime.now(timezone.utc).isoformat()
    for src in SOURCES:
        got = 0
        for page in src["pages"]:
            try:
                text = fetch(page)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{src['insurer']} {page}: {e}")
                continue
            links = parse_links(page, text, src["name_prefix"])
            for lk in links:
                records.append({"insurer": src["insurer"], "doc_number_and_date": None,
                                "primary_benefits_text": None, "source_updated_at": now, **lk})
                got += 1
            if got:
                break  # 該公司第一個有商品連結的頁面即止
            time.sleep(INTERVAL)
        if not got:
            errors.append(f"{src['insurer']}: 公開頁未解析到商品 PDF 連結")
    # 去重（同公司+名稱+URL）
    uniq, seen = [], set()
    for r in records:
        k = (r["insurer"], r["raw_name"], r["raw_text_or_pdf_path"])
        if k not in seen:
            seen.add(k); uniq.append(r)
    return (uniq[:limit] if limit else uniq), errors

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "data" / "crawled_products.json"))
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()
    records, errors = crawl(a.limit)
    from collections import Counter
    print("抓到", len(records), dict(Counter(r["insurer"] for r in records)))
    for e in errors:
        print("卡點:", e)
    for r in records[:5]:
        print("範例:", r["insurer"], r["raw_name"], r["raw_text_or_pdf_path"][:90])
    if not a.check and records:
        Path(a.out).write_text(json.dumps(records, ensure_ascii=False, indent=1), encoding="utf-8")
        print("已寫入", a.out)
    return 0 if records else 1

if __name__ == "__main__":
    sys.exit(main())
