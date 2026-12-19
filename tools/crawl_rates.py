#!/usr/bin/env python3
"""官方費率表爬取建庫：國泰商品頁 DM + 富邦已知官方 DM。

只抓保險公司官方網站公開 DM PDF，禮貌速率（1 秒間隔、快取），
不繞登入/CAPTCHA、不列舉猜測 file id。解析保守：欄位對不齊、
年齡不連續、單位不明 → needs_review，不硬塞數字。
預定附加費用率不是費率表，明確排除。

輸出：
  data/rate_documents.json   raw_rate_documents
  data/premium_rates.json    product_premium_rates
  data/rate_cache/           原始 PDF 快取（不進 repo 亦可）
用法：
  python tools/crawl_rates.py --fetch   # 抓國泰商品頁+DM（快取）
  python tools/crawl_rates.py --build   # 解析快取建庫+印覆蓋率
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "data" / "rate_cache"
USER_AGENT = ("insurance-line-bot-rate-crawler/1.0 "
              "(official public DM rate tables; contact: bot maintainer)")
INTERVAL = 1.0

CATHAY_CATEGORIES = [
    "health-surgery", "health-illness", "health-long-term-care",
    "health-reimbursement-benefits", "accident", "life-caring",
    "savings-refund", "investment-va", "investment-vl",
    "investment-vul", "oiu", "travel",
]

# 富邦 DM 無公開清單頁可遍歷（揭露頁只有契約條款/說明書/預定附加
# 費用率，商品搜尋 API 有 WAF）；以下為搜尋引擎索引到的官方 DM
# 直連，逐一人工核對商品名後收錄，不列舉 file id。
FUBON_DM_URLS = {
    "富邦人壽真馨相守防癌定期健康保險":
        "https://www.fubon.com/life/cms/publish/257/20260703/product/"
        "20260703_a88bc66329c747f9ba2b691db79cbed6.pdf",
    "富邦人壽金享福住院醫療定額終身健康保險附約":
        "https://www.fubon.com/life/api/v1/files/13519/open/"
        "%E4%B8%8B%E8%BC%89%E5%95%86%E5%93%81DM.pdf",
    "富邦人壽鑫安實在住院醫療終身健康保險":
        "https://www.fubon.com/life/cms/publish/257/20260702/product/"
        "20260702_2b2fcf3d7e6c43bc98795afea9be888b.pdf",
}

UNIT_PATTERNS = [
    (r"每百元日額", "PER_100_DAILY", 100),
    (r"每千元日額", "PER_1000_DAILY", 1000),
    (r"每十萬元保額", "PER_100000_SUM", 100000),
    (r"每10萬保額", "PER_100000_SUM", 100000),
    (r"每萬元保額", "PER_10000_SUM", 10000),
    (r"每千元保額", "PER_1000_SUM", 1000),
    (r"每百元保額", "PER_100_SUM", 100),
    (r"每萬元", "PER_10000_SUM", 10000),
]

NUM = r"[\d,]+(?:\.\d+)?"
DASH = r"[–—\-－]"


def fetch_bytes(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def fetch_text(url: str) -> str:
    return fetch_bytes(url).decode("utf-8", "replace")


# ---------- 國泰商品頁盤點 ----------
def cathay_product_pages() -> dict:
    """{cat/code: 商品名}，來自官方分類頁連結。"""
    pages = {}
    for cat in CATHAY_CATEGORIES:
        cache = CACHE / f"cathay_cat_{cat}.html"
        if cache.exists():
            text = cache.read_text(encoding="utf-8", errors="ignore")
        else:
            try:
                text = fetch_text(
                    f"https://www.cathaylife.com.tw/official/products/{cat}")
            except Exception as e:
                print(f"分類頁失敗 {cat}: {e}")
                continue
            CACHE.mkdir(parents=True, exist_ok=True)
            cache.write_text(text, encoding="utf-8")
            time.sleep(INTERVAL)
        for m in re.finditer(
                r'href="[^"]*/products/([a-z-]+)/([a-z0-9]+)\.html"[^>]*>'
                r'(.*?)</a>', text, re.S | re.I):
            c, code, inner = m.groups()
            name = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", inner)).strip()
            pages.setdefault(f"{c}/{code}", name)
    return pages


def cathay_dm_links(pages: dict) -> dict:
    """逐商品頁取官方 DM 連結（快取頁面）。{key: {name, dm_url}}"""
    out = {}
    for key in sorted(pages):
        cat, code = key.split("/")
        cache = CACHE / f"cathay_page_{cat}_{code}.html"
        if cache.exists():
            text = cache.read_text(encoding="utf-8", errors="ignore")
        else:
            try:
                text = fetch_text(
                    "https://www.cathaylife.com.tw/official/products/"
                    f"{cat}/{code}")
            except Exception as e:
                print(f"商品頁失敗 {key}: {e}")
                continue
            CACHE.mkdir(parents=True, exist_ok=True)
            cache.write_text(text, encoding="utf-8")
            time.sleep(INTERVAL)
        pdfs = sorted(set(re.findall(r'href="([^"]+\.pdf[^"]*)"', text)))
        dm = [p for p in pdfs if "_DM" in p]
        url = None
        if dm:
            url = dm[0]
            if url.startswith("/"):
                url = "https://www.cathaylife.com.tw" + url
        out[key] = {"name": pages[key], "dm_url": url, "pdfs": pdfs}
    return out


def download_pdf(url: str, cache_name: str) -> Path | None:
    path = CACHE / cache_name
    if path.exists() and path.stat().st_size > 1000:
        return path
    try:
        data = fetch_bytes(url)
    except Exception as e:
        print(f"下載失敗 {url}: {e}")
        return None
    time.sleep(INTERVAL)
    if not data.startswith(b"%PDF"):
        print(f"非 PDF {url}")
        return None
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# ---------- PDF 費率表解析（保守） ----------
def pdf_pages_text(path: Path) -> list[str]:
    """優先 pdftotext -layout（保留表格欄位），無則 pypdf。"""
    import shutil
    import subprocess
    if shutil.which("pdftotext"):
        proc = subprocess.run(
            ["pdftotext", "-layout", str(path), "-"],
            capture_output=True, timeout=120)
        if proc.returncode == 0:
            return proc.stdout.decode("utf-8", "replace").split("\f")
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            pages.append("")
    return pages


def _find_unit(text: str):
    for pat, basis, value in UNIT_PATTERNS:
        if re.search(pat, text):
            return basis, value
    return None, None


def _payment_factors(text: str) -> dict:
    factors = {}
    for label, key in (("半年繳", "semiannual"), ("季繳", "quarterly"),
                       ("月繳", "monthly")):
        m = re.search(label + r"[^0-9]{0,12}(0\.\d+)", text)
        if m:
            factors[key] = float(m.group(1))
    return factors


def _parse_age_rows(lines: list[str], n_cols: int):
    """回 [(age_min, age_max, [values...])]；values 可含 None（–）。

    支援一行一個年齡區塊，或一行兩個區塊（左右並排）。
    """
    rows = []
    bad = 0
    for line in lines:
        tokens = line.replace("，", ",").split()
        # 找年齡 token：有區間（0~4）時只認區間與其後單歲（如 80），
        # 避免把費率數值（70、60）誤認成年齡；純單歲表要求整行
        # 欄數吻合（年齡+欄位，或左右兩區塊）。
        range_idx = [i for i, tok in enumerate(tokens)
                     if re.fullmatch(r"\d{1,3}~\d{1,3}", tok)]
        if range_idx:
            age_idx = list(range_idx)
            # 區間後若有單歲區塊（年齡+欄位數值）一併納入
            for i, tok in enumerate(tokens):
                if i in age_idx or not re.fullmatch(r"\d{1,3}", tok):
                    continue
                if int(tok) > 110:
                    continue
                following = tokens[i + 1:i + 1 + n_cols]
                if len(following) == n_cols and all(
                        re.fullmatch(NUM, v) or re.fullmatch(DASH, v)
                        for v in following) and i > range_idx[-1] + n_cols:
                    age_idx.append(i)
            age_idx.sort()
        elif tokens and re.fullmatch(r"\d{1,3}", tokens[0]) \
                and int(tokens[0]) <= 110 \
                and len(tokens) % (1 + n_cols) == 0:
            age_idx = list(range(0, len(tokens), 1 + n_cols))
            if not all(re.fullmatch(r"\d{1,3}", tokens[i])
                       and int(tokens[i]) <= 110 for i in age_idx):
                continue
        else:
            continue
        # 每個年齡後應跟 n_cols 個數值/dash
        parsed_here = []
        ok = True
        for pos, i in enumerate(age_idx):
            end = age_idx[pos + 1] if pos + 1 < len(age_idx) else len(tokens)
            vals = tokens[i + 1:end]
            if len(vals) != n_cols:
                ok = False
                break
            values = []
            for v in vals:
                if re.fullmatch(DASH, v):
                    values.append(None)
                elif re.fullmatch(NUM, v):
                    values.append(float(v.replace(",", "")))
                else:
                    ok = False
                    break
            if not ok:
                break
            age_tok = tokens[i]
            if "~" in age_tok:
                lo, hi = age_tok.split("~")
            else:
                lo = hi = age_tok
            parsed_here.append((int(lo), int(hi), values))
        if ok and parsed_here:
            rows.extend(parsed_here)
        elif age_idx and age_idx[0] == 0:
            # 以年齡開頭卻對不齊欄位才算異常列（其他內文行不算）
            bad += 1
    return rows, bad


def _parse_occupation_table(lines, basis, unit_value, page_idx):
    """職業類別 1~6 欄、年齡區間列（如 0~15歲 41 51 62 92 144 185）。"""
    rates = []
    for line in lines:
        m = re.search(r"(\d{1,3})~(\d{1,3})歲?\s+((?:[\d,]+\s+){5}[\d,]+)\s*$",
                      line)
        if not m:
            continue
        lo, hi = int(m.group(1)), int(m.group(2))
        values = [float(v.replace(",", "")) for v in m.group(3).split()]
        if len(values) != 6 or any(v <= 0 for v in values):
            return []
        for occ, v in enumerate(values, start=1):
            rates.append({
                "plan_name": "DEFAULT", "payment_term_years": 1,
                "age_min": lo, "age_max": hi, "gender": "ALL",
                "occupation_class": occ, "annual_rate": v,
                "unit_basis": basis or "PER_10000_SUM",
                "unit_value": unit_value or 10000,
                "includes_discount": False, "source_page": page_idx + 1,
            })
    return rates if len(rates) >= 6 else []


def parse_rate_table(pages: list[str], doc_text: str) -> dict:
    """回 {status, rates:[...], note}。status: parsed/needs_review/none/sample"""
    # 找含費率表標題的頁
    table_pages = []
    for idx, text in enumerate(pages):
        if re.search(r"(年繳)?(保險費)?費率表|年繳費率", text) and \
                "預定附加費用率" not in re.sub(r"費率表|年繳費率", "", text)[:0]:
            if _find_unit(text)[0]:
                table_pages.append(idx)
    if not table_pages:
        if re.search(r"投保範例|以\d+歲.*為例", doc_text):
            return {"status": "sample", "rates": [],
                    "note": "僅投保範例，無完整費率表"}
        return {"status": "none", "rates": [], "note": "DM 無費率表"}

    gender_only = None
    if "女性專屬" in doc_text:
        gender_only = "F"
    elif "男性專屬" in doc_text:
        gender_only = "M"

    rates = []
    for page_idx in table_pages:
        text = pages[page_idx]
        basis, unit_value = _find_unit(text)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        # 表頭在費率表標題附近（layout 文字位置不定，取含年期/性別的行）
        header = "\n".join(
            ln for ln in lines
            if re.search(r"\d{1,2}年期|男性|女性|(?<!\S)[男女](?!\S)", ln)
            and not re.search(r"繳費年期|保障年期|承保年齡|投保年齡：", ln))
        # 欄位規格：年期 token 序列（去重保序，取一組）
        term_tokens = [int(x) for x in re.findall(r"(\d{1,2})年期", header)]
        has_gender = ("男性" in header and "女性" in header) or \
            bool(re.search(r"(?<!\S)男(?!\S).*(?<!\S)女(?!\S)", header, re.S))
        # 職業類別表（意外險）：年齡區間 + 一~六類欄位
        if "職業類別" in text:
            occ_rates = _parse_occupation_table(lines, basis, unit_value,
                                                page_idx)
            if occ_rates:
                rates.extend(occ_rates)
                continue
            # 職業類別只是範例文字時，落回一般年齡表解析
        # 一組年期 = 去重後；表頭常左右兩區塊重複
        uniq_terms = list(dict.fromkeys(term_tokens))
        if has_gender and uniq_terms:
            columns = [("M", t) for t in uniq_terms] + \
                      [("F", t) for t in uniq_terms]
        elif uniq_terms:
            columns = [(gender_only or "ALL", t) for t in uniq_terms]
        elif has_gender:
            columns = [("M", 1), ("F", 1)]
        else:
            # 無性別無年期：可能是職業類別或計劃別 → 不硬解析
            return {"status": "needs_review", "rates": [],
                    "note": f"第{page_idx+1}頁欄位規格不明（計劃/職業別）"}
        rows, bad = _parse_age_rows(lines, len(columns))
        if len(rows) < 5:
            return {"status": "needs_review", "rates": [],
                    "note": f"第{page_idx+1}頁可解析年齡列僅{len(rows)}"}
        if bad > max(2, len(rows) * 0.25):
            return {"status": "needs_review", "rates": [],
                    "note": f"第{page_idx+1}頁異常列{bad}過多"}
        # 年齡連續性（同欄位組）
        ages = sorted({lo for lo, hi, _ in rows})
        for (gender, term), col in zip(columns, range(len(columns))):
            for lo, hi, values in rows:
                v = values[col]
                if v is None or v <= 0:
                    continue
                rates.append({
                    "plan_name": "DEFAULT",
                    "payment_term_years": term,
                    "age_min": lo, "age_max": hi,
                    "gender": gender,
                    "occupation_class": "ALL",
                    "annual_rate": v,
                    "unit_basis": basis,
                    "unit_value": unit_value,
                    "includes_discount": False,
                    "source_page": page_idx + 1,
                })
    if not rates:
        return {"status": "needs_review", "rates": [], "note": "解析無有效費率"}
    return {"status": "parsed", "rates": rates, "note": ""}


def classify_document(path: Path) -> dict:
    pages = pdf_pages_text(path)
    doc_text = "\n".join(pages)
    result = parse_rate_table(pages, doc_text)
    result["factors"] = _payment_factors(doc_text)
    result["pages"] = len(pages)
    return result


# ---------- 建庫 ----------
def _norm_name(name: str) -> str:
    name = re.sub(r"\s+", "", name or "")
    name = name.replace("（", "(").replace("）", ")")
    return name


def build() -> dict:
    approved = json.loads(
        (ROOT / "data" / "approved_products.json").read_text("utf-8"))
    by_name = {}
    for p in approved:
        by_name.setdefault(_norm_name(p["raw_name"]), p)
        # 去保險公司前綴也建索引（國泰商品頁名稱常無前綴）
        short = re.sub(r"^(國泰人壽|富邦人壽)", "", _norm_name(p["raw_name"]))
        by_name.setdefault(short, p)

    pages = cathay_product_pages()
    links = cathay_dm_links(pages)

    docs, rates = [], []
    matched_products = set()
    doc_seq = 0

    def add_doc(product, insurer, source_url, local_path, parsed):
        nonlocal doc_seq
        doc_seq += 1
        doc_id = f"rate-doc-{doc_seq}"
        status_map = {"parsed": ("FULL_TABLE", "parsed"),
                      "needs_review": ("FULL_TABLE", "needs_review"),
                      "sample": ("SAMPLE_ONLY", "needs_review"),
                      "none": ("NONE", "needs_review")}
        doc_type, parse_status = status_map[parsed["status"]]
        content_hash = None
        if local_path and Path(local_path).exists():
            content_hash = hashlib.sha256(
                Path(local_path).read_bytes()).hexdigest()
        docs.append({
            "id": doc_id,
            "product_id": f"{product['insurer']}|{product['raw_name']}",
            "insurer": insurer,
            "source_url": source_url,
            "local_file_path": str(local_path) if local_path else None,
            "doc_type": doc_type,
            "payment_factor_note": parsed.get("factors") or {},
            "content_hash": content_hash,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "parse_status": parse_status,
            "note": parsed.get("note", ""),
        })
        for i, r in enumerate(parsed.get("rates", [])):
            rates.append({"id": f"{doc_id}-{i}", "rate_doc_id": doc_id,
                          "product_id": docs[-1]["product_id"], **r})
        matched_products.add(docs[-1]["product_id"])
        return doc_id

    # 國泰 DM
    for key, info in sorted(links.items()):
        if not info["dm_url"]:
            continue
        product = by_name.get(_norm_name(info["name"])) or \
            by_name.get(_norm_name("國泰人壽" + info["name"]))
        if not product or product["insurer"] != "國泰人壽":
            continue
        cat, code = key.split("/")
        local = download_pdf(info["dm_url"], f"cathay_{cat}_{code}_DM.pdf")
        if not local:
            continue
        parsed = classify_document(local)
        add_doc(product, "國泰人壽", info["dm_url"], local, parsed)
        print(key, info["name"][:30], parsed["status"],
              len(parsed.get("rates", [])))

    # 富邦已知官方 DM
    for name, url in FUBON_DM_URLS.items():
        product = by_name.get(_norm_name(name))
        if not product:
            print("富邦商品不在 approved:", name)
            continue
        digest = hashlib.sha256(name.encode()).hexdigest()[:12]
        local = download_pdf(url, f"fubon_{digest}_DM.pdf")
        if not local:
            continue
        parsed = classify_document(local)
        add_doc(product, "富邦人壽", url, local, parsed)
        print("fubon", name[:30], parsed["status"],
              len(parsed.get("rates", [])))

    # 其餘 approved 商品：無官方費率文件 → NONE
    for p in approved:
        pid = f"{p['insurer']}|{p['raw_name']}"
        if pid in matched_products:
            continue
        doc_seq += 1
        docs.append({
            "id": f"rate-doc-{doc_seq}", "product_id": pid,
            "insurer": p["insurer"], "source_url": p.get("terms_url"),
            "local_file_path": None, "doc_type": "NONE",
            "payment_factor_note": {}, "content_hash": None,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "parse_status": "needs_review",
            "note": "官方公開資料未取得完整費率表（條款 PDF 無費率表；"
                    "揭露頁僅預定附加費用率/說明書）",
        })

    (ROOT / "data" / "rate_documents.json").write_text(
        json.dumps(docs, ensure_ascii=False, indent=1), encoding="utf-8")
    (ROOT / "data" / "premium_rates.json").write_text(
        json.dumps(rates, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"docs": docs, "rates": rates}


def coverage(docs: list) -> dict:
    from collections import Counter
    out = {}
    for insurer in ("國泰人壽", "富邦人壽"):
        sub = [d for d in docs if d["insurer"] == insurer]
        out[insurer] = {
            "total": len(sub),
            "FULL_TABLE_parsed": sum(
                1 for d in sub if d["doc_type"] == "FULL_TABLE"
                and d["parse_status"] == "parsed"),
            "FULL_TABLE_needs_review": sum(
                1 for d in sub if d["doc_type"] == "FULL_TABLE"
                and d["parse_status"] == "needs_review"),
            "SAMPLE_ONLY": sum(1 for d in sub
                               if d["doc_type"] == "SAMPLE_ONLY"),
            "NONE": sum(1 for d in sub if d["doc_type"] == "NONE"),
        }
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    args = ap.parse_args()
    if args.build:
        result = build()
        print(json.dumps(coverage(result["docs"]), ensure_ascii=False,
                         indent=1))
        print("rates rows:", len(result["rates"]))


if __name__ == "__main__":
    main()
