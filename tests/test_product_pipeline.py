import pytest
from app.product_pipeline import ProductPipeline, rule_classify, validate_llm_output, segment_terms_text

EXAMPLES = [
    ("富邦人壽", "富邦人壽佳實在一年期住院醫療健康保險附約", "RIDER", False, "HEALTH"),
    ("富邦人壽", "富邦人壽愛實在一年期防癌醫療健康保險附約(HSW1/HSW2/HSW3)", "RIDER", False, "HEALTH"),
    ("富邦人壽", "富邦人壽每次住院醫療費用保險金團體健康保險批註條款(GH07)", "ENDORSEMENT", True, "HEALTH"),
    ("國泰人壽", "國泰人壽超實在自負額住院醫療健康保險附約（外溢型）", "RIDER", False, "HEALTH"),
    ("國泰人壽", "國泰人壽點實成金住院醫療終身保險（外溢型）", "MAIN", False, "HEALTH"),
]

def test_five_examples_rules():
    for insurer, name, role, group, statutory in EXAMPLES:
        r = rule_classify(name)
        assert (r["contract_role"], r["is_group"], r["statutory_type"]) == (role, group, statutory), name

def test_product_code_and_flags():
    r = rule_classify(EXAMPLES[1][1]); assert r["product_code"] == "HSW1/HSW2/HSW3" and "一年期" in r["feature_flags"]
    r = rule_classify(EXAMPLES[2][1]); assert r["product_code"] == "GH07"
    r = rule_classify(EXAMPLES[3][1]); assert "自負額" in r["feature_flags"] and "外溢型" in r["feature_flags"]
    r = rule_classify(EXAMPLES[4][1]); assert "終身" in r["feature_flags"]

def test_dedupe_and_versioning():
    p = ProductPipeline()
    rec = {"insurer": "富邦人壽", "raw_name": EXAMPLES[1][1], "doc_number_and_date": "金管保壽字第1號 2026-01-01"}
    id1, new1 = p.ingest(rec); id2, new2 = p.ingest(rec)
    assert new1 and not new2 and id1 == id2
    id3, new3 = p.ingest({**rec, "primary_benefits_text": "修訂版給付"})
    assert new3 and id3 != id1  # hash 異動新增版本不覆蓋

def test_group_isolated_and_query_gate():
    p = ProductPipeline()
    out = p.import_records([{"insurer": i, "raw_name": n} for i, n, *_ in EXAMPLES])
    assert out[2]["benefit_tags"] == []  # 團險批註不跑 LLM
    assert p.query_products() == []  # 預設 draft 不進查詢
    p.approve(out[0]["raw_id"]); p.approve(out[2]["raw_id"])
    names = [r["raw_name"] for r in p.query_products()]
    assert EXAMPLES[0][1] in names and EXAMPLES[2][1] not in names  # 團險/批註過濾

def test_llm_validation_strict():
    good = {"benefit_tags": ["實支實付"], "payment_mode": "實支實付", "scope_summary": "x", "confidence": 0.9, "needs_review": False, "review_reason": ""}
    assert validate_llm_output(good)
    with pytest.raises(ValueError): validate_llm_output({**good, "extra": 1})
    with pytest.raises(ValueError): validate_llm_output({**good, "benefit_tags": ["不存在標籤"]})

def test_segment_terms():
    seg = segment_terms_text("文號及日期：金管保壽字第1號。主要給付項目：住院醫療。保險範圍：...名詞定義：...")
    assert "primary_benefits" in seg and "scope" in seg

def test_approved_312_searchable_draft_not():
    from app.product_pipeline import load_approved_products, search_approved_products
    items = load_approved_products()
    assert len(items) == 312
    assert sum(p["insurer"] == "國泰人壽" for p in items) == 149
    assert sum(p["insurer"] == "富邦人壽" for p in items) == 163
    assert all(p["publish_status"] == "approved" and not p["is_group"] for p in items)
    assert search_approved_products("意萬平安")
    assert search_approved_products("真吉富")
    assert search_approved_products("幸福一生") == []  # draft 需覆核，查不到

def test_catalog_approved_command():
    from app import product_catalog
    cmd = product_catalog.parse_product_command("查商品條款 意萬平安")
    assert cmd["kind"] == "approved"
    card = product_catalog.messages_for_command(cmd)[0]
    dumped = str(card.to_dict())
    assert "意萬平安" in dumped and "cathaylife.com.tw" in dumped
    assert "'type': 'uri'" in dumped  # 條款走按鈕，不裸露長 URL
    assert product_catalog.parse_product_command("商品查詢")["kind"] == "categories"

def test_approved_products_text_uses_item_insurer():
    from app import product_catalog
    text = product_catalog.approved_products_text([{
        "insurer": "富邦人壽",
        "raw_name": "富邦人壽測試住院醫療健康保險附約",
        "benefit_tags": ["實支實付"],
        "terms_url": "https://www.fubon.com/life/api/v1/files/123/open/test.pdf",
    }])
    assert "富邦人壽公開資料" in text
    assert "國泰公開資料" not in text
