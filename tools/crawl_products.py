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
from urllib.parse import quote, urljoin, unquote

ROOT = Path(__file__).resolve().parent.parent
USER_AGENT = "insurance-line-bot-product-crawler/1.0 (official public product list; contact: bot maintainer)"
INTERVAL = 1.0
TIMEOUT = 30

SOURCES = [
    {"insurer": "國泰人壽", "name_prefix": "國泰人壽", "parser": "links",
     "pages": ["https://www.cathaylife.com.tw/official/laws-policies/public-info/info-insurance"]},
    # 富邦公開揭露頁的 SSR Nuxt payload 已含全部揭露文件；parser 只取
    # blockTitle「契約條款」區段，避免把其他揭露文件誤當商品條款。
    {"insurer": "富邦人壽", "name_prefix": "富邦人壽", "parser": "fubon_nuxt",
     "pages": ["https://www.fubon.com/life/investor/public-info1?c=commodity"]},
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

def _hydrate_nuxt_payload(payload: list):
    """還原 Nuxt/devalue payload：dict/list 內的值是 payload index 參照。"""
    memo: dict[int, object] = {}

    def hydrate(index):
        if index == -1:
            return None
        if index in memo:
            return memo[index]
        value = payload[index]
        if isinstance(value, dict):
            out: dict = {}
            memo[index] = out
            for key, ref in value.items():
                out[key] = hydrate(ref)
            return out
        if isinstance(value, list):
            # Reactive/Ref/Set/EmptyRef 等標記陣列只包住一個參照。
            if value and isinstance(value[0], str):
                out = hydrate(value[1]) if len(value) > 1 and value[0] != "EmptyRef" else None
                memo[index] = out
                return out
            out_list: list = []
            memo[index] = out_list
            out_list.extend(hydrate(ref) for ref in value)
            return out_list
        memo[index] = value
        return value

    return hydrate(0)


def _walk_dicts(value, seen=None):
    seen = seen if seen is not None else set()
    if isinstance(value, (dict, list)):
        if id(value) in seen:
            return
        seen.add(id(value))
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child, seen)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child, seen)


def _fubon_terms_url(text: str, file_info: dict) -> str:
    """依富邦官網 JS 的 getDownloadUrl 邏輯組官方 PDF 連結。"""
    file_url = str(file_info.get("fileUrl") or "")
    file_name = str(file_info.get("fileName") or file_info.get("fileOriginalName") or "").strip()
    file_id = file_info.get("fileId")
    if file_url.startswith("/publish/") and isinstance(file_id, int) and file_id > 0:
        safe_name = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]', "_", file_name).strip(" .")
        if safe_name and not safe_name.lower().endswith(".pdf"):
            safe_name += ".pdf"
        return ("https://www.fubon.com/life/api/v1/files/"
                f"{file_id}/open/{quote(safe_name)}")
    if file_url.startswith(("http://", "https://")):
        return file_url
    match = re.search(r'mediaBaseUrl:"([^"]+)"', text)
    media_base = (match.group(1) if match else "https://www.fubon.com/life/cms").rstrip("/")
    return media_base + file_url if file_url.startswith("/") else file_url


def parse_fubon_terms(page_url: str, text: str) -> list[dict]:
    """解析富邦公開揭露 SSR payload，只回傳「02 契約條款」文件。"""
    match = re.search(
        r'<script[^>]+id="__NUXT_DATA__"[^>]*>(.*?)</script>', text, re.S | re.I)
    if not match:
        return []
    try:
        root = _hydrate_nuxt_payload(json.loads(match.group(1)))
    except (ValueError, IndexError, KeyError, TypeError):
        return []

    terms_block_id = None
    content_lists = []
    for node in _walk_dicts(root):
        if node.get("title") == "契約條款" and node.get("id"):
            terms_block_id = node["id"]
        lists = node.get("contentLists")
        if isinstance(lists, list) and lists and all(isinstance(x, dict) for x in lists):
            content_lists.append(lists)
    if not terms_block_id:
        return []

    out, seen = [], set()
    for lists in content_lists:
        items = [x for x in lists
                 if isinstance(x.get("templateJson"), dict)
                 and x["templateJson"].get("blockTitleId") == terms_block_id]
        for item in sorted(items, key=lambda x: x.get("sortOrder") or 0):
            for file_info in item["templateJson"].get("block1s") or []:
                if not isinstance(file_info, dict):
                    continue
                name = re.sub(r"\s+", "", str(file_info.get("fileName") or "")).strip()
                if not name.startswith("富邦人壽") or len(name) < 8:
                    continue
                url = _fubon_terms_url(text, file_info)
                if not url.lower().split("?")[0].endswith(".pdf"):
                    continue
                if (name, url) in seen:
                    continue
                seen.add((name, url))
                codes = [str(c).strip() for c in file_info.get("hookedProductCode") or []
                         if str(c).strip()]
                out.append({
                    "raw_name": name,
                    "raw_source_url": page_url,
                    "raw_text_or_pdf_path": url,
                    "product_code": "/".join(codes) or None,
                    "source_section": "契約條款",
                })
    return out


def merge_records(existing: list[dict], new: list[dict],
                  limit: int | None = None) -> list[dict]:
    """合併爬蟲結果，避免單一來源失敗或 --limit 時覆寫掉既有資料。

    完整爬取（limit=None）時，有成功抓到的公司以新清單為準（可反映下架），
    沒抓到的公司保留既有紀錄；limit 模式只疊加、不刪除。
    """
    def key(rec):
        return (rec.get("insurer"), rec.get("raw_name"),
                rec.get("raw_text_or_pdf_path"))

    if limit is None:
        refreshed = {r.get("insurer") for r in new}
        merged = [r for r in existing if r.get("insurer") not in refreshed]
    else:
        merged = list(existing)
    positions = {key(r): i for i, r in enumerate(merged)}
    for rec in new:
        k = key(rec)
        if k in positions:
            merged[positions[k]] = rec
        else:
            positions[k] = len(merged)
            merged.append(rec)
    return merged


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
            if src.get("parser") == "fubon_nuxt":
                links = parse_fubon_terms(page, text)
            else:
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
        out_path = Path(a.out)
        existing = []
        if out_path.exists():
            try:
                loaded = json.loads(out_path.read_text(encoding="utf-8"))
                existing = loaded if isinstance(loaded, list) else []
            except (OSError, ValueError):
                existing = []
        merged = merge_records(existing, records, a.limit)
        out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
        print("合併後", len(merged), dict(Counter(r["insurer"] for r in merged)))
        print("已寫入", a.out)
    return 0 if records else 1

if __name__ == "__main__":
    sys.exit(main())
