"""參考保費覆蓋率改善方案 0/1/2/4/5/6 驗收。"""
import json
import random
from collections import Counter
from datetime import date

from app import ocr_rates, premium_rates
from app.product_compare import handler as h
from app.product_compare.catalog import load_products, pick_for_scenario
from app.product_compare.coverage import (approved_medical_coverage,
                                          coverage_report)
from app.product_compare.flex import comparison_bubble
from app.product_compare.models import ProductType

SAMPLE = "tests/fixtures/compare_sample_products.json"


def _texts(msgs):
    return json.dumps([m.to_dict() for m in msgs], ensure_ascii=False)


# 方案0
def test_coverage_report_medical_only():
    ok, _ = load_products("data/compare_products.json")
    docs = premium_rates.load_rate_documents()
    rate_ids = {d["product_id"] for d in docs
                if d["doc_type"] == "FULL_TABLE"
                and d["parse_status"] in ("parsed", "approved")}
    rows = coverage_report(ok, rate_ids)
    assert [r["type"] for r in rows] == [t.value for t in ProductType]
    assert sum(r["products"] for r in rows) == 4
    for r in rows:
        assert len(r["missing"]) == r["products"] - r["with_rate"]
    approved = json.load(open("data/approved_products.json", encoding="utf-8"))
    rows2 = approved_medical_coverage(approved, docs)
    assert sum(r["products"] for r in rows2) < 312  # 只算醫療候選
    for r in rows2:
        assert r["products"] == (r["with_rate"] + r["needs_review"]
                                 + r["sample_only"] + r["none"])


# 方案5 中立性：有費率不影響排序
def test_rate_availability_does_not_bias_order():
    ok, _ = load_products(SAMPLE)
    daily = [p for p in ok if p.type == ProductType.DAILY_HOSPITAL]
    assert len({p.insurer for p in daily}) >= 2
    rated = {daily[0].product_id}
    firsts = Counter(
        pick_for_scenario(ok, ProductType.DAILY_HOSPITAL,
                          rng=random.Random(i))[0].product_id in rated
        for i in range(50))
    assert 15 <= firsts[True] <= 35


# 方案6 日期與過期
def test_rate_dates_and_stale():
    docs = premium_rates.load_rate_documents()
    assert all("effective_date" in d and "source_date" in d for d in docs)
    assert premium_rates.is_stale("2025-11-19", date(2026, 12, 19))  # 13個月
    assert not premium_rates.is_stale("2026-12-19", date(2026, 12, 19))
    assert not premium_rates.is_stale(None, date(2026, 12, 19))


# 方案2 範例一致/不一致
def test_example_match_and_mismatch():
    ex = premium_rates.load_examples()
    assert len(ex) == 20
    pid = next(iter(ex))
    e = ex[pid]["examples"][0]
    hit = premium_rates.example_text(pid, age=e["age"], gender=e["sex"])
    assert f"{e['annual']:,}" in hit and "官方投保範例" in hit
    miss = premium_rates.example_text(pid, age=e["age"] + 25,
                                      gender="F" if e["sex"] == "M" else "M")
    assert f"{e['annual']:,}" not in miss and "需試算" in miss
    assert premium_rates.example_text("不存在|商品", age=30, gender="M") is None


# 方案4 官方按鈕 + 使用者自行輸入不儲存
def test_official_quote_button_and_user_premium():
    p = h.BY_ID["cathay_hospital_2026"]
    bubble = json.dumps(comparison_bubble(p), ensure_ascii=False)
    assert "到官網試算" in bubble and "cathaylife.com.tw" in bubble
    assert "我有業務員報的保費" in bubble
    fubon = h.BY_ID["fubon_hospital_2026"]
    assert "到官網試算" not in json.dumps(
        comparison_bubble(fubon), ensure_ascii=False)  # 未知連結不顯示
    h.reset_session("UT-UP")
    h.handle("UT-UP", {"action": ["compare_scenario"], "sc": ["reimbursement"]})
    h.handle("UT-UP", {"action": ["compare_user_premium"],
                       "id": ["cathay_hospital_2026"]})
    msgs = h.user_premium_text("UT-UP", "23500")
    s = _texts(msgs)
    assert "23,500" in s and "使用者自行輸入" in s
    assert "23500" not in json.dumps(h._sessions["UT-UP"])  # 不儲存
    assert h.user_premium_text("UT-UP", "23500") is None


# 方案1 OCR 五項檢查 + 故意改壞一格
def _rows(corrupt=False):
    rows = []
    for age, m, f in [(20, 1000, 900), (30, 1500, 1400), (40, 2200, 2000),
                      (50, 3200, 2900)]:
        if corrupt and age == 40:
            m = 51200  # 故意改壞：5,120→51,200 類錯誤
        rows.append({"age_min": age, "age_max": age + 9, "gender": "M",
                     "plan_name": "DEFAULT", "payment_term_years": 20,
                     "annual_rate": m})
        rows.append({"age_min": age, "age_max": age + 9, "gender": "F",
                     "plan_name": "DEFAULT", "payment_term_years": 20,
                     "annual_rate": f})
    return rows


def test_ocr_checks_pass_and_corruption_caught():
    good = ocr_rates.check_ocr_rows(
        _rows(), example={"age": 35, "gender": "M", "annual": 1500})
    assert good["all_pass"] and good["status"] == "ocr_reviewed_待人工審核"
    bad = ocr_rates.check_ocr_rows(_rows(corrupt=True))
    assert not bad["all_pass"]
    assert not bad["checks"]["age_increasing"]["pass"]
    parsed = ocr_rates.parse_ocr_rows("30~34 1,500 1,400\n40~44 2200 2000")
    assert len(parsed) == 4
