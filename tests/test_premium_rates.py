"""保費試算核心測試（規格三、4）：年齡邊界/單位換算/超齡/缺表/防回退。

費率一律合成數字，不用真實個人資料。
"""
from datetime import date

import pytest

from app import intent_gate, premium_rates


# ---------- 保險年齡邊界 ----------
def test_insurance_age_six_month_boundary():
    birth = date(1990, 5, 10)
    # 11/10 剛好滿 6 個月零數 → 不進位
    assert premium_rates.insurance_age(birth, date(2020, 11, 10)) == 30
    # 11/11 超過 6 個月 → 進位 +1
    assert premium_rates.insurance_age(birth, date(2020, 11, 11)) == 31
    # 生日當天足歲
    assert premium_rates.insurance_age(birth, date(2020, 5, 10)) == 30
    # 生日前一天、零數近 12 個月 → 進位
    assert premium_rates.insurance_age(birth, date(2020, 5, 9)) == 30


# ---------- 單位換算 ----------
def test_unit_conversion():
    # PER_100_DAILY 換算 1,000 元日額乘 10
    assert premium_rates.convert_rate(86, "PER_100_DAILY", "daily", 1000) == 860
    # PER_10000_SUM 換算 100 萬保額乘 100
    assert premium_rates.convert_rate(
        290, "PER_10000_SUM", "sum", 1_000_000) == 29_000
    # PER_100_SUM 換算 1,000 日額乘 10
    assert premium_rates.convert_rate(1344, "PER_100_SUM", "daily", 1000) == 13_440
    # PER_PLAN 不換算
    assert premium_rates.convert_rate(5000, "PER_PLAN", "sum", 1_000_000) == 5000


def test_payment_factors_default_and_table():
    assert premium_rates.payment_amount(10_000, "monthly") == pytest.approx(880)
    assert premium_rates.payment_amount(10_000, "semiannual") == pytest.approx(5200)
    assert premium_rates.payment_amount(
        10_000, "monthly", {"monthly": 0.09}) == pytest.approx(900)


# ---------- 合成費率庫 ----------
@pytest.fixture
def fake_rates(monkeypatch):
    docs = [
        {"id": "d1", "product_id": "國泰人壽|合成醫療險",
         "doc_type": "FULL_TABLE", "parse_status": "parsed"},
        {"id": "d2", "product_id": "富邦人壽|合成無表險",
         "doc_type": "NONE", "parse_status": "needs_review"},
        {"id": "d3", "product_id": "富邦人壽|合成待審險",
         "doc_type": "FULL_TABLE", "parse_status": "needs_review"},
        {"id": "d4", "product_id": "國泰人壽|合成意外險",
         "doc_type": "FULL_TABLE", "parse_status": "approved"},
    ]
    rates = [
        {"id": "r1", "rate_doc_id": "d1", "product_id": "國泰人壽|合成醫療險",
         "plan_name": "DEFAULT", "payment_term_years": 20,
         "age_min": 0, "age_max": 60, "gender": "M",
         "occupation_class": "ALL", "annual_rate": 100,
         "unit_basis": "PER_100_DAILY", "unit_value": 100,
         "includes_discount": False, "source_page": 1},
        {"id": "r2", "rate_doc_id": "d3", "product_id": "富邦人壽|合成待審險",
         "plan_name": "DEFAULT", "payment_term_years": 20,
         "age_min": 0, "age_max": 60, "gender": "ALL",
         "occupation_class": "ALL", "annual_rate": 999,
         "unit_basis": "PER_100_DAILY", "unit_value": 100,
         "includes_discount": False, "source_page": 1},
        {"id": "r3", "rate_doc_id": "d4", "product_id": "國泰人壽|合成意外險",
         "plan_name": "DEFAULT", "payment_term_years": 1,
         "age_min": 15, "age_max": 70, "gender": "ALL",
         "occupation_class": 1, "annual_rate": 500,
         "unit_basis": "PER_100000_SUM", "unit_value": 100000,
         "includes_discount": False, "source_page": 2},
    ]
    monkeypatch.setattr(premium_rates, "_docs_cache", docs)
    monkeypatch.setattr(premium_rates, "_rates_cache", rates)


def test_quote_ok_and_over_age(fake_rates):
    q = premium_rates.quote("國泰人壽|合成醫療險", 30, "M")
    assert q["status"] == "ok" and q["rows"][0]["annual_rate"] == 100
    # 20 年期承保上限 60，輸入 62 → 超齡阻擋，不回 0
    q = premium_rates.quote("國泰人壽|合成醫療險", 62, "M")
    assert q["status"] == "over_age" and q["age_max"] == 60


def test_quote_no_table_and_needs_review_excluded(fake_rates):
    assert premium_rates.quote(
        "富邦人壽|合成無表險", 30, "M")["status"] == "no_table"
    # needs_review 的表不可進正式試算
    assert premium_rates.quote(
        "富邦人壽|合成待審險", 30, "M")["status"] == "no_table"


def test_quote_need_occupation(fake_rates):
    assert premium_rates.quote(
        "國泰人壽|合成意外險", 30, "M")["status"] == "need_occupation"
    assert premium_rates.quote(
        "國泰人壽|合成意外險", 30, "M",
        occupation_class=1)["status"] == "ok"


# ---------- 打字試算解析 ----------
def test_parse_quote_request():
    req = premium_rates.parse_quote_request("30歲 男 比較住院日額")
    assert req["age"] == 30 and req["gender"] == "M"
    assert req["category"] == "medical"
    assert req["age_is_insurance_age"] is True
    req = premium_rates.parse_quote_request("45歲女比較癌症險保費")
    assert req["gender"] == "F" and req["category"] == "cancer"
    assert premium_rates.parse_quote_request("保費試算") == {"need": "age"}
    assert premium_rates.parse_quote_request("30歲比較醫療險保費")["need"] \
        == "gender"


def test_no_regression_chitchat_and_followup():
    # 閒聊/商品追問不被試算攔截
    assert premium_rates.parse_quote_request("我很開心") is None
    assert premium_rates.parse_quote_request("還有其他款商品") is None
    result = intent_gate.classify_product_followup(
        "還有其他款商品", "PRODUCT_MENU", "medical")
    assert result is not None
    assert result.intent == intent_gate.PRODUCT_MORE


def test_quote_card_compliance_and_no_table_label(fake_rates, monkeypatch):
    fake_product = {"insurer": "富邦人壽", "raw_name": "合成無表險",
                    "benefit_tags": [], "statutory_type": "HEALTH"}
    monkeypatch.setattr(
        premium_rates.product_catalog, "approved_by_category",
        lambda cat: [fake_product])
    card = premium_rates.build_quote_card("medical", 30, "M")
    text = str(card.contents.to_dict())
    assert "暫無官方費率表" in text
    assert "實際保費與能否承保仍以保險公司核保結果" in text
    assert "保險年齡 30 歲" in text
