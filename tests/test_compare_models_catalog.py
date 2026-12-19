import random
from collections import Counter
import os
SAMPLE = os.path.join(os.path.dirname(__file__), "fixtures", "compare_sample_products.json")
from app.product_compare.catalog import load_products, pick_for_scenario, others_of_type
from app.product_compare.models import ProductType, normalize_name


def test_mislabel_is_rejected():  # P4、D2
    ok, rejected = load_products(SAMPLE)
    reasons = dict(rejected)
    assert "DEMO-A-MISLABEL" in reasons
    assert any("理賠方式必須是 actual_expense_capped" in r for r in reasons["DEMO-A-MISLABEL"])
    assert all(p.product_id != "DEMO-A-MISLABEL" for p in ok)


def test_stopped_product_hidden():  # D8
    ok, rejected = load_products(SAMPLE)
    assert "DEMO-D-DAILY-STOPPED" in dict(rejected)
    assert all(p.on_sale for p in ok)


def test_duplicate_insurer_prefix_removed():  # P2
    assert normalize_name("國泰人壽", "國泰人壽｜國泰人壽 真漾心安住院醫療終身保險") == "真漾心安住院醫療終身保險"
    ok, _ = load_products(SAMPLE)
    a = next(p for p in ok if p.product_id == "DEMO-A-DAILY")
    assert "甲人壽" not in a.name


def test_one_per_insurer_max_three_same_type():  # P3、D3
    ok, _ = load_products(SAMPLE)
    picks = pick_for_scenario(ok, ProductType.DAILY_HOSPITAL, rng=random.Random(1))
    assert 1 <= len(picks) <= 3
    assert len({p.insurer for p in picks}) == len(picks)
    assert all(p.type == ProductType.DAILY_HOSPITAL for p in picks)


def test_order_rotates():  # D3：連續 20 次，第一張不會永遠同一家
    ok, _ = load_products(SAMPLE)
    firsts = Counter(pick_for_scenario(ok, ProductType.DAILY_HOSPITAL, rng=random.Random(i))[0].insurer
                     for i in range(20))
    assert len(firsts) >= 2


def test_swap_list_excludes_current():
    ok, _ = load_products(SAMPLE)
    others = others_of_type(ok, ProductType.DAILY_HOSPITAL, {"DEMO-A-DAILY"})
    assert [p.product_id for p in others] == ["DEMO-B-DAILY"]
