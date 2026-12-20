"""查找保險商品測試：products.json 結構、查找流程、比較卡、文字路由不衝突。"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage, TextMessage
from linebot.v3.webhooks import (
    MessageEvent, PostbackContent, PostbackEvent, TextMessageContent, UserSource,
)

import app.main as main
from app import product_catalog as pc

ROOT = Path(__file__).resolve().parent.parent
REQUIRED_FIELDS = {
    "product_id", "insurer", "name", "category", "category_label", "form",
    "features", "benefits", "waiting_period", "renewal", "premium_type",
    "suitable_for", "cautions", "strengths", "weaknesses", "source_pdf",
}


# ---------------------------------------------------------------- 資料結構
def test_products_json_structure_complete():
    data = json.loads((ROOT / "data" / "products.json").read_text(encoding="utf-8"))
    assert len(data) == 7
    policies = {p["policy_id"] for p in
                json.loads((ROOT / "data" / "policies.json").read_text(encoding="utf-8"))}
    for product in data:
        assert REQUIRED_FIELDS <= set(product), product["product_id"]
        assert product["product_id"] in policies  # 與條款問答同一商品 id
        assert product["category"] in pc.CATEGORIES
        assert 3 <= len(product["features"]) <= 5
        assert all(f.strip() for f in product["features"])
        # 特色標註條款依據頁碼
        assert all("條款第" in f and "頁" in f for f in product["features"])
        for field in ("benefits", "waiting_period", "renewal", "premium_type",
                      "suitable_for", "cautions", "strengths", "weaknesses"):
            assert product[field].strip(), (product["product_id"], field)
        assert (ROOT / product["source_pdf"]).exists()


def test_category_counts():
    assert len(pc.products_by_category("medical")) == 2
    assert len(pc.products_by_category("surgery")) == 2
    assert len(pc.products_by_category("cancer")) == 1
    assert len(pc.products_by_category("usd_life")) == 2
    # 同類比較必須跨公司
    for cat in ("medical", "surgery", "usd_life"):
        insurers = {p["insurer"] for p in pc.products_by_category(cat)}
        assert len(insurers) == 2


# ---------------------------------------------------------------- 文字路由
@pytest.mark.parametrize("text,expected", [
    ("商品查詢", {"kind": "categories"}),
    ("查找保險商品", {"kind": "categories"}),
    ("查商品 國泰醫療", {"kind": "detail", "product_id": "cathay_hospital_2026"}),
    ("查商品 富邦美金", {"kind": "detail", "product_id": "fubon_usd_life_2026"}),
    ("比較醫療險", {"kind": "compare", "category": "medical"}),
    ("比較美金儲蓄", {"kind": "compare", "category": "usd_life"}),
    ("比較手術", {"kind": "compare", "category": "surgery"}),
    ("比較癌症", {"kind": "compare", "category": "cancer"}),
    ("商品比較", {"kind": "categories", "mode": "compare"}),
])
def test_parse_product_command(text, expected):
    assert pc.parse_product_command(text) == expected


@pytest.mark.parametrize("text", [
    "等待期幾天？", "國泰真康順手術賠多少", "富邦愛實在防癌給付多少",
    "保單健診", "理賠預審", "條款查詢", "同步保單",
])
def test_parse_does_not_intercept_other_flows(text):
    assert pc.parse_product_command(text) is None


# ---------------------------------------------------------------- 卡片
def _flex_text(node, acc):
    if isinstance(node, dict):
        if node.get("type") == "text":
            acc.append(node.get("text", ""))
        if node.get("type") == "button":
            acc.append(node.get("action", {}).get("label", ""))
        for v in node.values():
            _flex_text(v, acc)
    elif isinstance(node, list):
        for v in node:
            _flex_text(v, acc)
    return acc


def test_category_and_list_and_detail_cards():
    card = pc.build_category_card()
    texts = " ".join(_flex_text(card.to_dict(), []))
    for label in ("醫療", "手術", "癌症", "美金/外幣壽險", "壽險", "年金"):
        assert label in texts

    lst = pc.build_product_list_card("medical")
    texts = " ".join(_flex_text(lst.to_dict(), []))
    assert "共 57 款" in texts

    detail = pc.build_product_detail_card(pc.get_product("fubon_cancer_2025"))
    texts = " ".join(_flex_text(detail.to_dict(), []))
    assert "90日" in texts and "非保證續保" in texts and "商品特色" in texts


def test_comparison_card_and_summary():
    for cat in ("medical", "surgery", "usd_life"):
        msgs = pc.messages_for_command({"kind": "compare", "category": cat})
        assert isinstance(msgs[0], FlexMessage)
        assert isinstance(msgs[1], TextMessage)
        assert "先看結論" in msgs[1].text and len(msgs[1].text) <= 320
        assert "不是叫你買哪一款" in pc.comparison_detail_text(cat)
        texts = " ".join(_flex_text(msgs[0].to_dict(), []))
        for row in ("賠什麼", "要等多久", "能續保嗎", "優點", "弱點"):
            assert row in texts


def test_single_product_category_explains_no_comparison():
    summary = pc.comparison_summary_text("cancer")
    assert "只有 1 款" in summary and "愛實在" in summary


# ---------------------------------------------------------------- 主流程整合
@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main.registry._user_active_policy.clear()
    return out


class FakeApi:
    def __init__(self, out):
        self.out = out

    def reply_message(self, req):
        self.out.append(req.messages)

    def push_message(self, req):
        self.out.append(req.messages)


_seq = [5000]


def _eid():
    _seq[0] += 1
    return f"pc{_seq[0]}"


def text_event(text, user="U1"):
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="dummy", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text, quote_token="dummy"),
    )


def postback_event(data, user="U1"):
    return PostbackEvent(
        type="postback", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="dummy", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data),
    )


def run(sent, event):
    main._dispatch(FakeApi(sent),
                   SimpleNamespace(get_message_content=lambda message_id: b"img"), event)


def test_text_flow_browse_detail_compare(sent):
    run(sent, text_event("商品查詢"))
    # v3：入口先需求情境 Quick Reply，不再倒類別清單
    assert "你最擔心哪一種情況" in sent[0][0].text
    run(sent, text_event("查商品 國泰醫療"))
    texts = " ".join(_flex_text(sent[1][0].to_dict(), []))
    assert "新實全心意" in texts
    run(sent, text_event("比較醫療險"))
    assert isinstance(sent[2][0], FlexMessage)
    assert len(sent[2]) == 1 and "先看結論" in " ".join(_flex_text(sent[2][0].to_dict(), []))
    # Quick Reply 精簡 4 顆
    qr = sent[2][-1].quick_reply
    assert [i.action.data for i in qr.items] == [
        "act=menu_checkup", "act=menu_claim_calc",
        "act=menu_product_cmp", "act=menu_advisor"]


def test_postback_flow_and_terms_lock(sent):
    run(sent, postback_event("action=product_categories"))
    assert "你最擔心哪一種情況" in sent[0][0].text
    run(sent, postback_event("action=compare_scenario&sc=other"))
    assert isinstance(sent[1][0], FlexMessage)  # 其他類型接312款類別卡
    run(sent, postback_event("action=product_category&cat=usd_life"))
    run(sent, postback_event("action=product_detail&id=cathay_usd_life_2026"))
    run(sent, postback_event("action=product_compare&cat=usd_life"))
    assert all(isinstance(m[0], FlexMessage) for m in sent[1:])
    assert len(sent[4]) == 1 and "先看結論" in " ".join(_flex_text(sent[4][0].to_dict(), []))
    # 特色卡「問這款條款」鎖定商品供條款問答
    run(sent, postback_event("action=product_terms&id=cathay_usd_life_2026"))
    assert "已鎖定商品" in sent[5][0].text
    assert main.registry._user_active_policy["U1"] == "cathay_usd_life_2026"


def test_product_query_no_consent_needed(sent):
    # 公開商品資訊：未同意隱私的新用戶也能查（同條款查詢）
    run(sent, text_event("商品查詢", user="NEW_USER_X"))
    assert "你最擔心哪一種情況" in sent[0][0].text


def test_category_card_shows_all_approved_products():
    from app import product_pipeline
    approved = product_pipeline.load_approved_products()
    assert len(approved) == 312
    counts = {code: len(pc.approved_by_category(code)) for code in pc.APPROVED_CATEGORIES}
    assert sum(counts.values()) == 312
    texts = " ".join(_flex_text(pc.build_category_card().to_dict(), []))
    assert "共 312 款" in texts
    for code, info in pc.APPROVED_CATEGORIES.items():
        assert f"{info['label']}（{counts[code]} 款" in texts
    # 類別清單是已上架商品，不是只有精選 7 款
    lst = " ".join(_flex_text(pc.build_product_list_card("cancer").to_dict(), []))
    assert "共 26 款" in lst
    assert pc.parse_product_command("還有其他款商品") == {"kind": "more"}
