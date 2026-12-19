"""方案1：字型損壞 PDF 的 OCR 費率自動檢查。

OCR 抽出的列一律只標待人工審核（source=ocr_reviewed 待審），
不直接進 premium_rates 試算。5 項檢查全過才進人工抽查。
列格式：{age_min, age_max, gender(M/F/ALL), plan_name,
payment_term_years, annual_rate}
"""
from __future__ import annotations

import re


def parse_ocr_rows(text: str) -> list[dict]:
    """從 OCR 文字保守抽列：年齡（或區間）+ 至少兩個金額（男/女）。

    抽不到就回空清單，不猜欄位。金額須為正整數樣式。
    """
    rows = []
    for line in (text or "").splitlines():
        line = line.replace(",", "").replace("，", "")
        m = re.match(r"\s*(\d{1,2})(?:\s*[~\-–]\s*(\d{1,2}))?\s+(.+)$", line)
        if not m:
            continue
        nums = re.findall(r"\b\d{2,7}\b", m.group(3))
        if len(nums) < 2:
            continue
        lo = int(m.group(1))
        hi = int(m.group(2)) if m.group(2) else lo
        if lo > 100 or hi > 110 or hi < lo:
            continue
        for gender, val in (("M", nums[0]), ("F", nums[1])):
            rows.append({"age_min": lo, "age_max": hi, "gender": gender,
                         "plan_name": "DEFAULT", "payment_term_years": None,
                         "annual_rate": int(val)})
    return rows


def check_ocr_rows(rows: list[dict], example: dict | None = None,
                   expected_age_range: tuple | None = None) -> dict:
    """5 項檢查。example: {age, gender, annual} DM 範例對照（可選）。"""
    checks = {}

    # 1 年齡遞增：同性別/方案/年期，保費大致隨年齡增加。
    # 容忍小幅波動（<=10% 下降），大幅跳升後跌回（如 5120→51200）視為異常。
    ok, detail = True, ""
    groups: dict = {}
    for r in rows:
        groups.setdefault((r.get("gender"), r.get("plan_name"),
                           r.get("payment_term_years")), []).append(r)
    for key, g in groups.items():
        g = sorted(g, key=lambda x: x["age_min"])
        for a, b in zip(g, g[1:]):
            if b["annual_rate"] < a["annual_rate"] * 0.9:
                ok = False
                detail = (f"{key} {a['age_min']}歲 {a['annual_rate']} → "
                          f"{b['age_min']}歲 {b['annual_rate']} 大幅下降")
            if a["annual_rate"] and b["annual_rate"] > a["annual_rate"] * 3:
                ok = False
                detail = (f"{key} {a['age_min']}歲 {a['annual_rate']} → "
                          f"{b['age_min']}歲 {b['annual_rate']} 跳升逾3倍，疑似OCR多一位數")
    checks["age_increasing"] = {"pass": ok and bool(rows),
                                "detail": detail or f"{len(rows)} 列遞增檢查"}

    # 2 男女欄位：兩欄都有數值、年齡列對齊
    ages_m = {(r["age_min"], r["age_max"]) for r in rows if r.get("gender") == "M"}
    ages_f = {(r["age_min"], r["age_max"]) for r in rows if r.get("gender") == "F"}
    checks["gender_columns"] = {
        "pass": bool(ages_m) and ages_m == ages_f,
        "detail": f"男 {len(ages_m)} 列、女 {len(ages_f)} 列"}

    # 3 格式：正整數、無 0/O 1/l 類殘字（annual_rate 型別與值檢查）
    bad = [r for r in rows if not isinstance(r.get("annual_rate"), int)
           or r["annual_rate"] <= 0]
    checks["format"] = {"pass": bool(rows) and not bad,
                        "detail": f"異常 {len(bad)} 格"}

    # 4 範例對照
    if example:
        hit = [r for r in rows if r["age_min"] <= example["age"] <= r["age_max"]
               and r.get("gender") in (example.get("gender"), "ALL")]
        checks["example_match"] = {
            "pass": bool(hit) and any(r["annual_rate"] == example["annual"]
                                      for r in hit),
            "detail": f"範例 {example}，表格 {[r['annual_rate'] for r in hit]}"}
    else:
        checks["example_match"] = {"pass": None, "detail": "無 DM 範例可對照"}

    # 5 完整性：年齡連續無漏列（區間或逐歲）
    ages = sorted({(r["age_min"], r["age_max"]) for r in rows})
    gaps = []
    for (_, hi), (lo2, _) in zip(ages, ages[1:]):
        if lo2 > hi + 1:
            gaps.append((hi, lo2))
    range_ok = True
    if expected_age_range and ages:
        range_ok = (ages[0][0] <= expected_age_range[0]
                    and ages[-1][1] >= expected_age_range[1])
    checks["completeness"] = {
        "pass": bool(ages) and not gaps and range_ok,
        "detail": f"年齡 {ages[0][0]}~{ages[-1][1]}，缺口 {gaps}" if ages
        else "無列"}

    passed = all(c["pass"] for c in checks.values() if c["pass"] is not None)
    return {"checks": checks, "all_pass": passed,
            "status": "ocr_reviewed_待人工審核" if passed else "needs_review",
            "source": "ocr_reviewed" if passed else "ocr_unreviewed"}
