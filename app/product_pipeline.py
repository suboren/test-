"""富邦/國泰保險商品匯入與雙層自動分類管線（獨立模組，不改既有爬蟲）。

原始層 raw_insurance_products：去重留版，hash 異動新增版本不覆蓋。
分類層 classified_insurance_products：正交欄位，規則可重跑。
第一層確定性規則；第二層 LLM 介面可抽換，預設 Mock/dry-run，不呼叫付費 API。
覆核閘門：needs_review / confidence<0.8 / 衝突 / 複合型 → draft。
查詢預設：is_group=false AND contract_role IN (MAIN,RIDER) AND publish_status=approved。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

CLASSIFIER_VERSION = "rules-v1+mock-llm-v1"
BENEFIT_TAGS = ["實支實付","住院日額","手術","特定處置","自負額","實支帳戶","癌症險","重大傷病","重大疾病","特定傷病","長期照顧","意外傷害","骨折","壽險","年金","旅平險","海外突發疾病","外溢型","其他"]
PAYMENT_MODES = ["實支實付","定額給付","實支或日額擇優","一次金","帳戶型","混合","未知"]

DDL = """
CREATE TABLE IF NOT EXISTS raw_insurance_products(
 id INTEGER PRIMARY KEY AUTOINCREMENT, insurer TEXT NOT NULL, raw_name TEXT NOT NULL,
 doc_number_and_date TEXT, primary_benefits_text TEXT, raw_source_url TEXT,
 raw_text_or_pdf_path TEXT, source_updated_at TEXT, content_hash TEXT NOT NULL,
 dedupe_key TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, ingested_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS classified_insurance_products(
 id INTEGER PRIMARY KEY AUTOINCREMENT, raw_product_id INTEGER NOT NULL REFERENCES raw_insurance_products(id),
 contract_role TEXT NOT NULL, is_group INTEGER NOT NULL, statutory_type TEXT NOT NULL,
 product_style TEXT, product_code TEXT, benefit_tags TEXT NOT NULL DEFAULT '[]',
 feature_flags TEXT NOT NULL DEFAULT '[]', payment_mode TEXT NOT NULL DEFAULT '未知',
 scope_summary TEXT NOT NULL DEFAULT '資訊不足', confidence REAL NOT NULL DEFAULT 0,
 needs_review INTEGER NOT NULL DEFAULT 1, review_reason TEXT NOT NULL DEFAULT '',
 publish_status TEXT NOT NULL DEFAULT 'draft', classifier_version TEXT NOT NULL,
 UNIQUE(raw_product_id, classifier_version));
"""

def content_hash(rec: dict) -> str:
    payload = json.dumps({k: rec.get(k) for k in ("insurer","raw_name","doc_number_and_date","primary_benefits_text","raw_source_url","raw_text_or_pdf_path","source_updated_at")}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()

def dedupe_key(rec: dict) -> str:
    if rec.get("doc_number_and_date"):
        return f"{rec['insurer']}|{rec['doc_number_and_date']}"
    return f"{rec['insurer']}|{rec['raw_name']}"

# ---- 第一層規則 ----
def rule_classify(raw_name: str) -> dict:
    n = raw_name or ""
    role = "ENDORSEMENT" if "批註條款" in n else "ADDITIONAL" if "附加條款" in n else "RIDER" if "附約" in n else "MAIN"
    is_group = any(k in n for k in ("團體", "團險", "學生暨教職員"))
    if any(k in n for k in ("健康保險", "醫療", "防癌", "癌症")):
        statutory = "HEALTH"
    elif any(k in n for k in ("傷害保險", "意外")):
        statutory = "ACCIDENT"
    elif "年金" in n:
        statutory = "ANNUITY"
    elif any(k in n for k in ("壽險", "生存保險", "生死合險")):
        statutory = "LIFE"
    else:
        statutory = "UNKNOWN"
    style = "利率變動型" if "利率變動型" in n else "萬能型" if "萬能" in n else "投資型" if "變額" in n else "傳統型"
    codes = []
    for group in re.findall(r"[（(]([^）)]*)[）)]", n):
        for tok in group.split("/"):
            tok = tok.strip()
            if re.fullmatch(r"[A-Za-z]{1,4}\d{1,3}[A-Za-z]?", tok):
                codes.append(tok)
    flags = [f for f in ("外溢型", "自負額", "一年期", "定期", "終身") if f in n]
    return {"contract_role": role, "is_group": is_group, "statutory_type": statutory,
            "product_style": style, "product_code": "/".join(codes) or None, "feature_flags": flags}

def segment_terms_text(text: str, limit: int = 4000) -> dict:
    """條款文本基礎切段：文號及日期/主要給付項目/保險範圍/名詞定義前段。"""
    text = text or ""
    out = {}
    for key, pats in {"doc_number_and_date": ["文號", "核准", "核備", "備查"],
                      "primary_benefits": ["主要給付項目"],
                      "scope": ["保險範圍", "承保範圍"],
                      "definitions": ["名詞定義"]}.items():
        for p in pats:
            i = text.find(p)
            if i >= 0:
                out[key] = text[i:i+800].strip()
                break
    out["excerpt"] = text[:limit]
    return out

# ---- 第二層 LLM（介面可抽換，預設 Mock）----
class MockLLM:
    """離線 mock：只依名稱關鍵字給標籤，不猜測未提及給付。"""
    def annotate(self, raw_name: str, excerpt: str) -> dict:
        n = raw_name + " " + (excerpt or "")[:500]
        tags = []
        for kw, tag in [("防癌","癌症險"),("癌症","癌症險"),("實支","實支實付"),("住院醫療","實支實付"),
                        ("日額","住院日額"),("手術","手術"),("自負額","自負額"),("外溢","外溢型"),
                        ("重大傷病","重大傷病"),("重大疾病","重大疾病"),("長期照顧","長期照顧"),
                        ("意外","意外傷害"),("壽險","壽險"),("年金","年金")]:
            if kw in n and tag not in tags:
                tags.append(tag)
        composite = ("先定額" in n or "帳戶" in n)
        return {"benefit_tags": tags or ["其他"],
                "payment_mode": "帳戶型" if composite else ("實支實付" if "實支實付" in tags else "未知"),
                "scope_summary": "資訊不足" if not tags else f"{raw_name}之核心保障（mock 標註，待條款確認）",
                "confidence": 0.85 if tags else 0.5,
                "needs_review": composite or not tags,
                "review_reason": "複合型（先定額後實支/帳戶型）需人工覆核" if composite else ("" if tags else "名稱資訊不足")}

def validate_llm_output(obj) -> dict:
    if not isinstance(obj, dict):
        raise ValueError("LLM output must be JSON object")
    allowed = {"benefit_tags","payment_mode","scope_summary","confidence","needs_review","review_reason"}
    if set(obj) - allowed:
        raise ValueError(f"extra fields: {set(obj)-allowed}")
    if set(obj) != allowed:
        raise ValueError("missing fields")
    if not isinstance(obj["benefit_tags"], list) or any(t not in BENEFIT_TAGS for t in obj["benefit_tags"]):
        raise ValueError("benefit_tags outside whitelist")
    if obj["payment_mode"] not in PAYMENT_MODES:
        raise ValueError("payment_mode invalid")
    if not (0.0 <= float(obj["confidence"]) <= 1.0):
        raise ValueError("confidence out of range")
    return obj

class ProductPipeline:
    def __init__(self, db_path: str = ":memory:", llm=None, dry_run: bool = True):
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(DDL)
        self.llm = llm or MockLLM()
        self.dry_run = dry_run  # True 時第二層用 mock，不呼叫付費 API

    def ingest(self, rec: dict) -> tuple[int, bool]:
        """回傳 (raw_id, is_new_version)。同鍵同 hash 去重；hash 異動新增版本。"""
        h = rec.get("content_hash") or content_hash(rec)
        key = dedupe_key(rec)
        row = self.conn.execute("SELECT id,content_hash,version FROM raw_insurance_products WHERE dedupe_key=? ORDER BY version DESC LIMIT 1", (key,)).fetchone()
        if row and row["content_hash"] == h:
            return row["id"], False
        version = (row["version"] + 1) if row else 1
        cur = self.conn.execute(
            "INSERT INTO raw_insurance_products(insurer,raw_name,doc_number_and_date,primary_benefits_text,raw_source_url,raw_text_or_pdf_path,source_updated_at,content_hash,dedupe_key,version,ingested_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (rec["insurer"], rec["raw_name"], rec.get("doc_number_and_date"), rec.get("primary_benefits_text"),
             rec.get("raw_source_url"), rec.get("raw_text_or_pdf_path"), rec.get("source_updated_at"),
             h, key, version, datetime.now(timezone.utc).isoformat()))
        self.conn.commit()
        return cur.lastrowid, True

    def classify(self, raw_id: int) -> dict:
        raw = dict(self.conn.execute("SELECT * FROM raw_insurance_products WHERE id=?", (raw_id,)).fetchone())
        r = rule_classify(raw["raw_name"])
        seg = segment_terms_text(raw.get("primary_benefits_text") or "")
        llm_out = {"benefit_tags": [], "payment_mode": "未知", "scope_summary": "資訊不足",
                   "confidence": 0.0, "needs_review": True, "review_reason": "團體險/批註條款隔離，未跑 LLM"}
        if not r["is_group"] and r["contract_role"] != "ENDORSEMENT":
            llm_out = validate_llm_output(self.llm.annotate(raw["raw_name"], seg.get("excerpt", "")))
        # 衝突偵測：名稱壽險但標籤醫療實支等
        conflict = r["statutory_type"] == "LIFE" and "實支實付" in llm_out["benefit_tags"]
        needs_review = bool(llm_out["needs_review"] or conflict or llm_out["confidence"] < 0.8)
        reason = llm_out["review_reason"] + ("；規則/LLM衝突" if conflict else "")
        status = "draft"  # 預設 draft，人工覆核後才 approved
        self.conn.execute(
            """INSERT OR REPLACE INTO classified_insurance_products
               (raw_product_id,contract_role,is_group,statutory_type,product_style,product_code,benefit_tags,feature_flags,payment_mode,scope_summary,confidence,needs_review,review_reason,publish_status,classifier_version)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (raw_id, r["contract_role"], int(r["is_group"]), r["statutory_type"], r["product_style"], r["product_code"],
             json.dumps(llm_out["benefit_tags"], ensure_ascii=False), json.dumps(r["feature_flags"], ensure_ascii=False),
             llm_out["payment_mode"], llm_out["scope_summary"], llm_out["confidence"], int(needs_review),
             reason, status, CLASSIFIER_VERSION))
        self.conn.commit()
        return {**r, **llm_out, "needs_review": needs_review, "review_reason": reason, "publish_status": status}

    def import_records(self, records: list[dict]) -> list[dict]:
        out = []
        for rec in records:
            raw_id, is_new = self.ingest(rec)
            cls = self.classify(raw_id)
            out.append({"raw_id": raw_id, "new_version": is_new, "raw_name": rec["raw_name"], **cls})
        return out

    def query_products(self, keyword: str = "") -> list[dict]:
        rows = self.conn.execute(
            """SELECT r.raw_name, r.insurer, c.* FROM classified_insurance_products c
               JOIN raw_insurance_products r ON r.id=c.raw_product_id
               WHERE c.is_group=0 AND c.contract_role IN ('MAIN','RIDER') AND c.publish_status='approved'
               AND r.raw_name LIKE ?""", (f"%{keyword}%",)).fetchall()
        return [dict(x) for x in rows]

    def approve(self, raw_id: int):
        self.conn.execute("UPDATE classified_insurance_products SET publish_status='approved' WHERE raw_product_id=?", (raw_id,))
        self.conn.commit()

APPROVED_PATH = Path(__file__).resolve().parent.parent / "data" / "approved_products.json"
_approved_cache = None

def load_approved_products(path=None):
    """部署用已核准商品（Lin 核准上架）；查詢時再過濾一次防呆。"""
    global _approved_cache
    if path is None and _approved_cache is not None:
        return _approved_cache
    try:
        data = json.loads((path or APPROVED_PATH).read_text(encoding="utf-8"))
    except Exception:
        data = []
    data = [p for p in data if p.get("publish_status") == "approved"
            and not p.get("is_group") and p.get("contract_role") in ("MAIN", "RIDER")]
    if path is None:
        _approved_cache = data
    return data

def search_approved_products(keyword: str = "", limit: int = 5):
    kw = (keyword or "").replace(" ", "").replace("　", "")
    items = load_approved_products()
    if not kw:
        return items[:limit]
    exact = [p for p in items if kw in p["raw_name"].replace(" ", "")]
    if exact:
        return exact[:limit]
    return [p for p in items if kw in ''.join(p.get('benefit_tags') or [])][:limit]
