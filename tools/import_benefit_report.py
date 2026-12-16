#!/usr/bin/env python3
"""本機匯入工具：解析去識別化保險保障報表 Markdown，產出 Carol 建檔資料。

用法：
  python tools/import_benefit_report.py <report.md> \
      [--json-out payload.json] [--line-text-out filing.txt]

- 只在本機解析，不上傳、不寫入 repo；輸出不含姓名/保單號（保單以代號）。
- 第 1 頁生命資產表為保障彙總基準；保單明細只核對張數與年繳保費。
- 產出的 LINE 文字可由使用者本人貼給 Carol「保障彙總建檔」完成更正，
  不需要後台匯入，也不需要 LINE user id。
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.benefit_summary import (BenefitItem, BenefitSummary, classify_label,
                                 format_amount, parse_benefit_summary_text)

# 區段前綴：避免同名項目（住院日額/失能扶助金每月等）互相覆蓋，
# 並讓 classify_label 能正確歸類。
SECTION_PREFIX = {
    "身故保障": "", "意外保障": "意外", "長期照護": "長期照護",
    "終身醫療": "終身醫療", "重大疾病": "", "醫療實支實付": "醫療實支",
    "醫療定額": "醫療定額", "癌症保障": "癌症", "生存給付": "",
    "住院日額合計": "",
}
# 標籤正規化：讓健診 headline 抓到正確代表額。
LABEL_FIX = {
    "初次罹患重度": "癌症初次罹患重度",
    "初次罹患初期/原位癌": "癌症初次罹患初期/原位癌",
    "初次罹患輕度": "癌症初次罹患輕度",
    "疾病給付": "疾病住院日額合計",
    "意外給付": "意外住院日額合計",
    "癌症給付": "癌症住院日額合計",
    "醫院雜費限額": "醫療實支雜費限額",
    "失能保險金(一次)": "長期照護失能保險金(一次)",
}
AMOUNT_RE = re.compile(
    r"([0-9]+(?:\.[0-9]+)?)\s*(億|萬|千)?\s*元?\s*(?:[~～\-–—至]\s*"
    r"([0-9]+(?:\.[0-9]+)?)\s*(億|萬|千)?)?")
MULT = {"億": 100_000_000, "萬": 10_000, "千": 1_000}


def _yuan(num, unit, fallback):
    return float(num) * MULT.get(unit or fallback or "", 1)


def parse_amount(text):
    m = AMOUNT_RE.search(text.replace(",", ""))
    if not m:
        return None, None
    lo_fallback = None if "元" in m.group(0).split("~")[0] else m.group(4)
    lo = _yuan(m.group(1), m.group(2), lo_fallback)
    hi = _yuan(m.group(3), m.group(4), m.group(2)) if m.group(3) else None
    if hi is not None and hi < lo:
        lo, hi = hi, lo
    return lo, hi


def normalize_label(section, label):
    if label in LABEL_FIX:
        return LABEL_FIX[label]
    prefix = SECTION_PREFIX.get(section, "")
    if prefix and prefix not in label:
        return prefix + label
    return label


def parse_report(md: str):
    """回傳 (BenefitSummary, 核對資訊 dict)。"""
    page1 = md.split("## 第 2 頁")[0]
    items, section = {}, ""
    for line in page1.splitlines():
        h = re.match(r"###\s+(.+)", line)
        if h:
            section = h.group(1).strip()
            continue
        row = re.match(r"\|\s*([^|]+?)\s*\|\s*([^|]*?)\s*\|", line)
        if not row or row.group(1) in ("保障項目", "---"):
            continue
        label_raw, amount_text = row.group(1).strip(), row.group(2).strip()
        if not amount_text:
            continue  # 空白=來源未列，不等於零，略過
        lo, hi = parse_amount(amount_text)
        if lo is None or lo <= 0:
            continue
        label = normalize_label(section, label_raw)
        unit = "lump"
        if "日額" in label or "每日" in label or "/天" in amount_text:
            unit = "daily"
        elif "每月" in label:
            unit = "monthly"
        items[label] = BenefitItem(category=classify_label(label), label=label,
                                   amount_min=lo, amount_max=hi, unit=unit)
    # 補齊第 1 頁未列、但保障分析表「合計」欄有的給付（稽核發現漏項）；
    # 只補非重疊項目：一般身故終身保障（不同口徑）、意外加護/燒燙傷
    # （與加護病房/燒燙傷病房重疊）不補，避免重複計算與 headline 誤判。
    supplement = {
        ("長期照護", "完全失能扶助金(每年)"): "長期照護完全失能扶助金(每年)",
        ("重大疾病", "特定傷病扶助金(每月)"): "特定傷病扶助金(每月)",
        ("終身醫療", "緊急轉送保險金"): "終身醫療緊急轉送保險金",
        ("意外保障", "意外住院手術"): "意外住院手術",
        ("意外保障", "意外門診手術"): "意外門診手術",
        ("意外保障", "意外內臟或腦損傷手術"): "意外內臟或腦損傷手術",
        ("意外保障", "意外脫臼"): "意外脫臼",
    }
    sec, cols = "", None
    for line in md.splitlines():
        h = re.match(r"###\s+(.+)", line)
        if h:
            sec = h.group(1).strip()
            continue
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells[0] == "保障項目":
            cols = cells[1:]
            continue
        label = supplement.get((sec, cells[0]))
        if not label or label in items or not cols or "合計" not in cols:
            continue
        amount_text = cells[1 + cols.index("合計")]
        lo, hi = parse_amount(amount_text)
        if lo is None or lo <= 0:
            continue
        unit = "monthly" if "每月" in label else \
            "yearly" if "每年" in label else "lump"
        items[label] = BenefitItem(category=classify_label(label),
                                   label=label, amount_min=lo,
                                   amount_max=hi, unit=unit)
    policies = re.findall(r"^### 保單 (\d+)｜(.+)$", md, re.M)
    totals = {}
    m = re.search(r"新台幣年繳總保費：([\d,]+)元 \| 美元年繳總保費：([\d,]+)元"
                  r" \| 澳幣年繳總保費：([\d,]+)元", md)
    if m:
        totals = {"twd": int(m.group(1).replace(",", "")),
                  "usd": int(m.group(2).replace(",", "")),
                  "aud": int(m.group(3).replace(",", ""))}
    m = re.search(r"年繳保費\(台幣\)：([\d,]+)元", md)
    premium_twd = int(m.group(1).replace(",", "")) if m else None
    summary = BenefitSummary(
        user_id="", items=list(items.values()), source="report_import",
        annual_premium_twd=premium_twd, policy_count=len(policies) or None)
    info = {"policy_count": len(policies), "premium_totals": totals,
            "annual_premium_twd": premium_twd,
            "implied_usd_rate": (
                round((premium_twd - totals["twd"]) / totals["usd"], 2)
                if premium_twd and totals.get("usd") else None)}
    return summary, info


def filing_text(summary: BenefitSummary) -> str:
    """產生可貼給 Carol 的建檔文字（去識別化，只有給付項目與金額）。"""
    lines = ["保障彙總建檔"]
    if summary.policy_count:
        lines.append(f"保單張數 {summary.policy_count}張")
    if summary.annual_premium_twd:
        lines.append(f"年繳保費 {summary.annual_premium_twd:,.0f}元")
    for item in summary.items:
        suffix = "/天" if item.unit == "daily" else \
            "/月" if item.unit == "monthly" else \
            "/年" if item.unit == "yearly" else ""
        if item.amount_max is not None and item.amount_max != item.amount_min:
            amount = f"{item.amount_min:,.0f}~{item.amount_max:,.0f}元"
        else:
            amount = f"{item.amount_min:,.0f}元"
        lines.append(f"{item.label} {amount}{suffix}")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("report")
    ap.add_argument("--json-out")
    ap.add_argument("--line-text-out")
    args = ap.parse_args()
    md = Path(args.report).read_text(encoding="utf-8")
    summary, info = parse_report(md)
    # 自我核對：建檔文字 round-trip 後項目數與代表額必須一致
    rt = parse_benefit_summary_text(
        filing_text(summary).split("\n", 1)[1], "")
    assert len(rt.items) == len(summary.items), (
        f"round-trip 項目數不符 {len(rt.items)} vs {len(summary.items)}")
    assert rt.annual_premium_twd == summary.annual_premium_twd
    assert rt.policy_count == summary.policy_count
    print(f"保單 {info['policy_count']} 張；年繳保費 {info['premium_totals']}；"
          f"台幣換算總額 {info['annual_premium_twd']}；"
          f"隱含美元匯率 {info['implied_usd_rate']}")
    print(f"保障彙總項目 {len(summary.items)} 項，代表額：")
    for cat in summary.by_category():
        head = summary.headline(cat)
        if head:
            print(f"  {cat}：{head.label} {format_amount(head)}")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(
            {"benefit_summary": summary.to_dict(), "reconcile": info},
            ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON payload 已寫入 {args.json_out}")
    if args.line_text_out:
        Path(args.line_text_out).write_text(filing_text(summary),
                                           encoding="utf-8")
        print(f"LINE 建檔文字已寫入 {args.line_text_out}")


if __name__ == "__main__":
    main()
