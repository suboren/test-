"""方案1：15 款字型損壞 PDF 本機 OCR 搶救（tesseract chi_tra+eng）。

產出 data/ocr_rate_rows.json（待人工審核，source=ocr_reviewed 待審，
不進 premium_rates 試算）與 docs/rate-ocr-report-2026-12-19.md。
用法：.venv/bin/python tools/ocr_rates.py
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from app.ocr_rates import check_ocr_rows  # noqa: E402

ROW_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[-~–]\s*(\d{1,2})\s+([\d,]{2,7})\s+([\d,]{2,7})(?!\d)")
SINGLE_RE = re.compile(r"(?<!\d)(\d{2})\s+([\d,]{3,7})\s+([\d,]{3,7})(?!\d)")


def ocr_pdf_pages(pdf: Path, pages: list[int]) -> str:
    texts = []
    with tempfile.TemporaryDirectory() as td:
        for page in pages:
            prefix = str(Path(td) / f"p{page}")
            subprocess.run(["pdftoppm", "-png", "-r", "300", "-f", str(page),
                            "-l", str(page), str(pdf), prefix],
                           check=True, capture_output=True)
            for img in sorted(Path(td).glob(f"p{page}*.png")):
                out = subprocess.run(
                    ["tesseract", str(img), "stdout", "-l", "chi_tra+eng",
                     "--psm", "6"], capture_output=True, text=True)
                texts.append(out.stdout)
    return "\n".join(texts)


def parse_rows(text: str) -> list[dict]:
    rows, seen = [], set()
    for line in text.splitlines():
        m = ROW_RE.search(line)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            vals = (m.group(3), m.group(4))
        else:
            m2 = SINGLE_RE.search(line)
            if not m2:
                continue
            lo = hi = int(m2.group(1))
            vals = (m2.group(2), m2.group(3))
        if hi < lo or hi > 110 or (lo, hi) in seen:
            continue
        seen.add((lo, hi))
        for gender, v in zip(("M", "F"), vals):
            rows.append({"age_min": lo, "age_max": hi, "gender": gender,
                         "plan_name": "DEFAULT", "payment_term_years": None,
                         "annual_rate": int(v.replace(",", ""))})
    return sorted(rows, key=lambda r: (r["age_min"], r["gender"]))


def main() -> None:
    docs = json.loads((BASE / "data/rate_documents.json").read_text())
    targets = [d for d in docs if d["doc_type"] == "FULL_TABLE"
               and d["parse_status"] == "needs_review"]
    results, report = {}, [
        "# OCR 搶救 15 款字型損壞費率表報告（方案1，2026-12-19）", "",
        "本機 tesseract 5.3.4（chi_tra+eng）+ pdftoppm 300dpi，免費本機工具。",
        "OCR 列一律待人工審核（source=ocr_reviewed 待審），未進試算；",
        "人工抽查每款至少 10 格與原 PDF 圖比對後才可上架。", ""]
    for d in targets:
        pdf = Path(d["local_file_path"])
        note = d.get("note", "")
        m = re.search(r"第(\d+)頁", note)
        pages = [int(m.group(1))] if m else [2, 3, 4]
        try:
            text = ocr_pdf_pages(pdf, pages)
            rows = parse_rows(text)
        except Exception as e:  # noqa: BLE001
            rows, text = [], f"OCR 失敗：{e}"
        result = check_ocr_rows(rows)
        results[d["product_id"]] = {
            "source": result["source"], "status": result["status"],
            "rows": rows, "checks": result["checks"],
            "note": note, "pdf": pdf.name}
        report.append(f"## {d['product_id']}")
        report.append(f"- PDF {pdf.name}，OCR 頁 {pages}，抽出 {len(rows)} 列，"
                      f"狀態 {result['status']}")
        for name, c in result["checks"].items():
            mark = "✅" if c["pass"] else "⚠️" if c["pass"] is None else "❌"
            report.append(f"- {mark} {name}：{c['detail']}")
        report.append("")
        print(d["product_id"], len(rows), result["status"])
    (BASE / "data/ocr_rate_rows.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1))
    (BASE / "docs/rate-ocr-report-2026-12-19.md").write_text(
        "\n".join(report) + "\n")
    passed = sum(1 for r in results.values() if r["rows"]
                 and r["status"].startswith("ocr_reviewed"))
    print(f"done: {len(results)} 款，檢查全過待人工審核 {passed} 款")


if __name__ == "__main__":
    main()
