import json
import random
import pytest
import os
SAMPLE = os.path.join(os.path.dirname(__file__), "fixtures", "compare_sample_products.json")
from app.product_compare.catalog import load_products, pick_for_scenario
from app.product_compare.flex import (comparison_message, scenario_quick_reply, claim_example_bubble,
                                  DISCLAIMER, ORDER_NOTE)
from app.product_compare.models import ProductType
# premium 改接 app.premium_rates（見 test_compare_flow）

BANNED = ("推薦", "最划算", "CP值", "CP 值")


def _ok():
    return load_products(SAMPLE)[0]


def test_quick_reply_first_layer():  # P3
    m = scenario_quick_reply()
    labels = [i["action"]["label"] for i in m["quickReply"]["items"]]
    assert "不確定，幫我分辨" in labels and len(labels) <= 13


def test_carousel_fixed_fields_and_buttons():  # P1、P2
    picks = pick_for_scenario(_ok(), ProductType.DAILY_HOSPITAL, rng=random.Random(0))
    m = comparison_message(picks, liff_url="https://liff.line.me/xxx")
    bubbles = m["contents"]["contents"]
    assert len(bubbles) == len(picks) + 1
    for b in bubbles[:-1]:
        labels = [c["contents"][0]["text"] for c in b["body"]["contents"][:5]]
        assert labels == ["解決什麼痛點", "怎麼理賠", "繳費與續保", "參考保費", "最容易踩雷的限制"]
        btn = [c["action"]["label"] for c in b["footer"]["contents"]]
        assert btn[:2] == ["看白話理賠範例", "挑另一款來比"]
        assert "條款" not in "".join(btn)                     # 條款不在首層按鈕
        header = b["header"]["contents"]
        assert header[1]["text"].count("人壽") == 1          # 公司名只出現一次
    s = json.dumps(m, ensure_ascii=False)
    assert DISCLAIMER in s and ORDER_NOTE in m["altText"]
    body = s.replace(DISCLAIMER, "").replace(ORDER_NOTE, "")   # 「非推薦排序」是允許的否定句
    assert not any(w in body for w in BANNED)


def test_mixed_types_rejected():  # D5
    ok = _ok()
    mixed = [p for p in ok if p.type == ProductType.DAILY_HOSPITAL][:1] + \
            [p for p in ok if p.type == ProductType.REIMBURSEMENT][:1]
    with pytest.raises(ValueError):
        comparison_message(mixed)


def test_empty_and_single_states():  # D7
    assert comparison_message([])["text"] == "目前尚未收錄此類商品。"
    one = [p for p in _ok() if p.type == ProductType.REIMBURSEMENT]
    assert "無法並排比較" in comparison_message(one)["altText"]


def test_clause_pdf_only_at_bottom_of_detail():  # P1
    p = _ok()[0]
    b = claim_example_bubble(p, "text")
    assert b["footer"]["contents"][-1]["action"]["label"] == "原始條款參考（PDF）"


def test_premium_lookup():  # D4：接既有 premium_rates，無官方費率表誠實標示
    from app import premium_rates
    q = premium_rates.quote("不存在|商品", 35, "F")
    assert q["status"] == "no_table" and q["rows"] == []
