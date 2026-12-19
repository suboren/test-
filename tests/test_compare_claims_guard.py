import os
SAMPLE = os.path.join(os.path.dirname(__file__), "fixtures", "compare_sample_products.json")
from app.product_compare.catalog import load_products
from app.product_compare.claims import calculate, SCENARIOS, template_text, DISCLAIMER_CLAIM
from app.product_compare.models import ProductType
from app.product_compare.rephrase import safe_rephrase
from app.product_compare import guard


def _get(pid):
    ok, _ = load_products(SAMPLE)
    return next(p for p in ok if p.product_id == pid)


def test_reimbursement_caps():  # D1：數字由程式算
    p = _get("DEMO-C-REIMB")
    r = calculate(p, SCENARIOS[ProductType.REIMBURSEMENT][0])
    assert r.total == 60_000 + 40_000          # 雜費上限 6 萬、手術上限 4 萬
    assert any(l.amount == 20_000 for l in r.not_covered)   # 雜費 8 萬超出 2 萬
    assert any(l.amount == 10_000 for l in r.not_covered)   # 手術 5 萬超出 1 萬


def test_daily_hospital_max_days():
    p = _get("DEMO-B-DAILY")
    r5, r15 = (calculate(p, s) for s in SCENARIOS[ProductType.DAILY_HOSPITAL])
    assert r5.total == 5_000 and r15.total == 10_000          # 最多給付 10 天
    assert any("超過最高給付天數的 5 天" in l.text for l in r15.not_covered)


def test_template_has_clause_and_disclaimer():
    r = calculate(_get("DEMO-C-REIMB"), SCENARIOS[ProductType.REIMBURSEMENT][0])
    t = template_text(r)
    assert "第 7 條" in t and "第 8 條" in t and DISCLAIMER_CLAIM in t


def test_insufficient_data():
    p = _get("DEMO-B-DAILY"); p.params = {}
    r = calculate(p, SCENARIOS[ProductType.DAILY_HOSPITAL][0])
    assert r.insufficient and template_text(r) == "此商品資料不足，無法試算。"


def test_guard_numbers_and_wan():
    assert guard.extract_numbers("約 10 萬元，雜費 60,000 元，第 7 條") == [100000, 60000, 7]
    assert guard.check("大概賠 10 萬（第 7 條）", {100000}, {"第 7 條"}) == []
    assert guard.check("大概賠 12 萬", {100000}, set())


def test_llm_wrong_number_falls_back_to_template():  # D1
    r = calculate(_get("DEMO-C-REIMB"), SCENARIOS[ProductType.REIMBURSEMENT][0])
    bad = lambda prompt: "這張可以賠 15 萬元！\n" + DISCLAIMER_CLAIM
    audit = []
    out = safe_rephrase(r, bad, audit)
    assert out == template_text(r)
    assert audit and audit[0]["problems"]


def test_llm_guarantee_wording_falls_back():
    r = calculate(_get("DEMO-B-DAILY"), SCENARIOS[ProductType.DAILY_HOSPITAL][0])
    bad = lambda prompt: "住院一定會賠 5,000 元，推薦您！\n" + DISCLAIMER_CLAIM
    assert safe_rephrase(r, bad) == template_text(r)


def test_llm_good_output_is_used():
    r = calculate(_get("DEMO-B-DAILY"), SCENARIOS[ProductType.DAILY_HOSPITAL][0])
    good = lambda prompt: "住院 5 天，每天 1,000 元，大約可領 5,000 元（第 8 條）。\n" + DISCLAIMER_CLAIM
    assert safe_rephrase(r, good).startswith("住院 5 天")


def test_llm_exception_falls_back():
    r = calculate(_get("DEMO-B-DAILY"), SCENARIOS[ProductType.DAILY_HOSPITAL][0])
    def boom(prompt): raise RuntimeError("timeout")
    assert safe_rephrase(r, boom) == template_text(r)
