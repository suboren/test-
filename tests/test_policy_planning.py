"""保單規劃：流程、引擎優先序/分配、預算充足度、商品對應、缺口扣除。"""
import json
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage
from linebot.v3.webhooks import (
    MessageEvent, PostbackContent, PostbackEvent, TextMessageContent, UserSource,
)

import app.main as main
from app import policy_planning as pp


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(pp.config, "gemini_configured", lambda: False)
    pp.sessions.clear("U1")
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    yield out
    pp.sessions.clear("U1")
    pp.sessions.clear("U_NEW_PLAN")


_seq = [1000]


def text_event(text, user="U1"):
    _seq[0] += 1
    return MessageEvent(
        type="message", mode="active", timestamp=0,
        webhook_event_id=f"p{_seq[0]}", reply_token="t",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text,
                                   quote_token="q"))


def postback_event(data, user="U1"):
    _seq[0] += 1
    return PostbackEvent(
        type="postback", mode="active", timestamp=0,
        webhook_event_id=f"p{_seq[0]}", reply_token="t",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data))


def run(event):
    main._dispatch(SimpleNamespace(), SimpleNamespace(), event)


def card_text(msg):
    return json.dumps(msg.contents.to_dict(), ensure_ascii=False)


# ---------------------------------------------------------------- 答案解析
def test_parse_answers():
    assert pp.parse_answer("gender", "女") == "female"
    assert pp.parse_answer("gender", "male") == "male"
    assert pp.parse_answer("gender", "不知道") is None
    assert pp.parse_answer("age", "35") == 35
    assert pp.parse_answer("age", "40-49歲") == 45
    assert pp.parse_answer("age", "60歲以上") == 65
    assert pp.parse_answer("budget", "36000") == 36000
    assert pp.parse_answer("budget", "3.6萬") == 36000
    assert pp.parse_answer("budget", "年預算3-6萬") == 45000
    assert pp.parse_answer("budget", "每月3000") == 36000
    assert pp.parse_answer("family", "主要收入者") == "earner"
    assert pp.parse_answer("family", "有小孩") == "children"
    assert pp.parse_answer("existing", "醫療和壽險都有") == "both"
    assert pp.parse_answer("existing", "跳過") == "skip"


# ---------------------------------------------------------------- 引擎
def test_young_single_low_budget_focuses_top_items():
    plan = pp.build_plan({"gender": "male", "age": 25, "budget": 8000,
                          "family": "single", "existing": "none"})
    assert plan.adequacy == "insufficient"
    assert [i.code for i in plan.funded_items] == ["medical", "cancer"]
    assert plan.deferred_items  # 明列延後，不假裝買足
    assert sum(i.allocation for i in plan.funded_items) == 8000
    text = pp.rule_explanation(plan)
    assert "不足以一次買足" in text and "延後" in text
    assert "不是保費報價" in text


def test_female_earner_priorities_and_targets():
    plan = pp.build_plan({"gender": "female", "age": 38, "budget": 60000,
                          "family": "earner", "existing": "none"})
    by_code = {i.code: i for i in plan.items}
    assert by_code["cancer"].target == 2_000_000
    assert by_code["life"].target == 5_000_000
    assert by_code["accident"].target == 2_000_000
    # 醫療第一、壽險（主要收入者）與癌症緊追
    assert plan.items[0].code == "medical"
    assert by_code["life"].priority <= 3
    assert sum(i.allocation for i in plan.funded_items) == 60000
    assert "女性癌症" in pp.rule_explanation(plan)


def test_older_age_adds_disability_and_lowers_life():
    plan = pp.build_plan({"gender": "male", "age": 62, "budget": 90000,
                          "family": "single", "existing": "both"})
    codes = [i.code for i in plan.items]
    assert "disability" in codes
    by_code = {i.code: i for i in plan.items}
    assert by_code["life"].target == 1_000_000
    assert "失能/長照" in pp.rule_explanation(plan)


def test_ample_budget_suggests_savings_only_after_protection():
    plan = pp.build_plan({"gender": "male", "age": 35, "budget": 150000,
                          "family": "married", "existing": "none"})
    assert plan.adequacy == "ample"
    assert plan.savings_suggested is True
    assert plan.savings_products
    assert all(p["category"] == "usd_life" for p in plan.savings_products)
    low = pp.build_plan({"gender": "male", "age": 35, "budget": 20000,
                         "family": "married", "existing": "none"})
    assert low.savings_suggested is False and low.savings_products == []


def test_product_mapping_and_no_product_categories():
    plan = pp.build_plan({"gender": "female", "age": 45, "budget": 90000,
                          "family": "children", "existing": "none"})
    by_code = {i.code: i for i in plan.items}
    med_cats = {p["category"] for p in by_code["medical"].products}
    assert med_cats <= {"medical", "surgery"} and med_cats
    assert {p["category"] for p in by_code["cancer"].products} == {"cancer"}
    assert by_code["accident"].products == []
    assert by_code["life"].products == []
    card = card_text(pp.build_plan_card(plan))
    assert "看特色" in card and "找顧問試算" in card
    assert "這類還沒有商品資料" in card


def test_filed_policies_deduct_existing_coverage():
    filed = {"醫療險": 300_000, "癌症 / 重大傷病": 1_000_000,
             "意外險": 0, "壽險 / 儲蓄": 5_000_000}
    plan = pp.build_plan({"gender": "male", "age": 40, "budget": 60000,
                          "family": "earner", "existing": "skip"},
                         filed_coverage=filed)
    by_code = {i.code: i for i in plan.items}
    assert plan.used_filed_policies is True
    assert by_code["medical"].gap == 0 and by_code["medical"].allocation == 0
    assert by_code["life"].gap == 0
    assert by_code["cancer"].gap == 1_000_000
    assert "建檔保單的實際額度" in pp.rule_explanation(plan)


def test_existing_answer_inference():
    plan = pp.build_plan({"gender": "male", "age": 35, "budget": 60000,
                          "family": "single", "existing": "both"})
    by_code = {i.code: i for i in plan.items}
    assert by_code["medical"].existing == 200_000
    assert by_code["medical"].gap == 100_000
    assert by_code["life"].gap == 0


def test_explanation_cites_evidence_and_formula():
    plan = pp.build_plan({"gender": "female", "age": 45, "budget": 45000,
                          "family": "children", "existing": "none"})
    text = pp.rule_explanation(plan)
    assert "依據：" in text and "還差多少（算法）" in text
    assert pp.DISCLAIMER in text


def test_gemini_explanation_cannot_change_numbers(monkeypatch):
    plan = pp.build_plan({"gender": "male", "age": 35, "budget": 45000,
                          "family": "single", "existing": "none"})
    captured = {}

    def fake_generate(prompt, **kw):
        captured["prompt"] = prompt
        return SimpleNamespace(text="• 先補醫療與癌症，壽險依責任再加。")

    monkeypatch.setattr(pp.config, "gemini_configured", lambda: True)
    monkeypatch.setattr(pp.config, "generate_content", fake_generate)
    text = pp.explain_with_ai(plan)
    assert "嚴禁新增、更改或重述任何金額" in captured["prompt"]
    assert "先補醫療與癌症" in text
    assert pp.rule_explanation(plan) not in text  # 不重複整段規則說明
    assert len(text) <= 320


# ---------------------------------------------------------------- 流程
def test_full_flow_by_buttons(sent, monkeypatch):
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (None, "no sheets"))
    run(text_event("保單規劃"))
    assert "保單規劃" in sent[0][0].text
    assert isinstance(sent[0][1], FlexMessage)
    for step, value in [("gender", "female"), ("age", "35"),
                        ("budget", "45000"), ("family", "earner"),
                        ("existing", "none")]:
        run(postback_event(f"action=plan_answer&step={step}&value={value}"))
    last = sent[-1]
    assert isinstance(last[0], FlexMessage)
    assert "保單規劃結果" in card_text(last[0])
    assert "先看結論" in last[1].text and len(last[1].text) <= 320
    assert pp.sessions.get("U1") is None  # 完成即清除，不保存問答


def test_full_flow_by_typing_and_restart(sent, monkeypatch):
    monkeypatch.setattr(main, "_load_checkup_summary",
                        lambda uid: (None, "no sheets"))
    run(text_event("保單規劃"))
    run(text_event("女"))
    run(text_event("重新規劃"))  # 中途重來
    assert pp.sessions.get("U1")["step"] == "gender"
    for answer in ["男", "28歲", "3萬", "單身", "沒有"]:
        run(text_event(answer))
    assert "保單規劃結果" in card_text(sent[-1][0])
    assert pp.sessions.get("U1") is None


def test_invalid_answer_reprompts(sent):
    run(text_event("保單規劃"))
    run(text_event("不知道"))
    assert "看不懂" in sent[-1][0].text
    assert pp.sessions.get("U1")["step"] == "gender"


def test_planning_requires_consent(sent):
    run(text_event("保單規劃", user="U_NEW_PLAN"))
    assert "隱私告知" in sent[-1][0].text
    assert pp.sessions.get("U_NEW_PLAN") is None


def test_menu_has_planning_and_qr_canonical(sent):
    from app.flex_menus import QUICK_REPLY_ITEMS, build_insurance_main_menu
    # V2.1 QR 改 canonical 四格，保單規劃保留在主選單
    assert [a for _l, a in QUICK_REPLY_ITEMS] == [
        "menu_checkup", "menu_claim_calc", "menu_product_cmp", "menu_advisor"]
    assert "action=start_planning" in card_text(build_insurance_main_menu())
    run(postback_event("action=start_planning"))
    assert isinstance(sent[-1][1], FlexMessage)
