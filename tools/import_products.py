#!/usr/bin/env python3
"""匯入爬蟲輸出 JSON（list of raw records）→ 雙層分類。預設 --dry-run 用 Mock LLM，不呼叫付費 API。
用法：python tools/import_products.py input.json [--db products.sqlite] [--dry-run]
"""
import argparse, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.product_pipeline import ProductPipeline

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--db", default=":memory:")
    ap.add_argument("--dry-run", action="store_true", default=True)
    a = ap.parse_args()
    records = json.loads(Path(a.input).read_text(encoding="utf-8"))
    pipe = ProductPipeline(a.db, dry_run=a.dry_run)
    for r in pipe.import_records(records):
        print(json.dumps(r, ensure_ascii=False, default=str))

if __name__ == "__main__":
    main()
