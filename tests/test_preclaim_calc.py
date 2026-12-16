"""理賠預審試算：依保戶實際額度計算，追問不得落入條款問答（截圖回報）。"""
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage
from linebot.v3.webhooks import MessageEvent, TextMessageContent, UserSource

import app.main as main
import app.preclaim as preclaim
from app.preclaim_calc import calculate, format_calc_text, is_amount_question

ROWS = [
    {"LINE User ID": "U1", "保險公司": "國泰人壽", "保單號碼": "******1234",
     "險種名稱": "新實全心意住院醫療附約", "主/附約": "附約", "保額/計畫別": "30萬元"},
    {"LINE User ID": "U1", "保險公司": "新光人壽", "保單號碼": "AB99998888",
     "險種名稱": "住院日額醫療附約", "主/附約": "附約", "保額/計畫別": "2,000元/日"},
    {"LINE User ID": "U1", "保險公司": "新光人壽", "保單號碼": "******8888",
     "險種名稱": "Go實在門診手術附約", "主/附約": "附約", "保額/計畫別": "10萬元"},
    {"LINE User ID": "U1", "保險公司": "富邦人壽", "保單號碼": "******7777",
     "險種名稱": "愛實在防癌附約", "主/附約": "附約", "保額/計畫別": "180萬元"},
    {"LINE User ID": "U1", "保險公司": "富邦人壽", "保單號碼": "******6666",
     "險種名稱": "意外傷害保險", "主/附約": "主約", "保額/計畫別": "163萬元"},
    {"LINE User ID": "U1", "保險公司": "富邦人壽", "保單號碼": "******5555",
     "險種名稱": "美利大運外幣利率變動型終身壽險", "主/附約": "主約", "保額/計畫別": "5萬美元"},
]


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(main, "_record_contact", lambda u, c: None)
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda u: list(ROWS))
    monkeypatch.setattr(main.registry, "get_policy_file", lambda pid: None)
    monkeypatch.setattr(main.registry, "_llm_route", lambda q, c: None)
    monkeypatch.setattr(main, "ask_insurance_question_with_history",
                        lambda **kw: f"條款回答：{kw['question']}")
    main.memory_manager.clear("U1")
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main.registry._user_active_policy.clear()
    preclaim.sessions.clear("U1")
    yield out
    preclaim.sessions.clear("U1")


_seq = [1000]


def text_event(text, user="U1"):
    _seq[0] += 1
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=f"p{_seq[0]}",
        reply_token="r", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text, quote_token="q"),
    )


def run(event):
    main._dispatch(SimpleNamespace(), SimpleNamespace(get_message_content=lambda i: b""), event)


def all_text(msgs):
    return "\n".join(getattr(m, "text", "") or "" for m in msgs)


def test_amount_question_detection():
    for q in ("試算額度可以理賠多少", "可以賠多少", "額度多少", "理賠多少錢"):
        assert is_amount_question(q)
    assert not is_amount_question("等待期幾天")


def test_calc_hospital_surgery_uses_actual_limits():
    calc = calculate(ROWS, "住院＋手術", "腹腔鏡膽囊切除，住2天，自費約6萬")
    text = format_calc_text(calc)
    assert "住院自費收據最多賠多少 30 萬元" in text
    assert "住院日額（住院一天給多少）" in text and "2,000" in text
    assert "手術定額上限 10 萬元" in text
    # 實支 min(6萬,30萬)=6萬 + 日額 2000x2=4000
    assert calc.estimate_total == 64_000
    assert "自己還要付" in text and "美利大運" not in text  # 美元壽險不列入
    assert "AB99998888" not in text and "******8888" in text  # 保單號遮罩


def test_calc_gap_when_self_pay_exceeds_limit():
    calc = calculate(ROWS, "住院＋手術", "住5天，自費約50萬")
    assert calc.estimate_total == 300_000 + 10_000
    assert "自己還要付：自費 50 萬元 − 大概可申請 31 萬元 = 19 萬元" in format_calc_text(calc)


def test_calc_cancer_and_accident_scenarios():
    cancer = calculate(ROWS, "其他疾病/意外", "確診癌症，自費約20萬")
    assert any(i.kind == "cancer" for i in cancer.items)
    assert "癌症定額 180 萬元" in format_calc_text(cancer)
    accident = calculate(ROWS, "其他疾病/意外", "車禍骨折住院，住3天，自費約8萬")
    assert any(i.kind == "accident" for i in accident.items)
    assert "意外定額 163 萬元" in format_calc_text(accident)


def test_calc_no_data_guides_upload_not_terms():
    text = format_calc_text(calculate([], "住院＋手術", "自費約6萬"))
    assert "查不到" in text and "照片" in text and "同步保單" in text


def test_screenshot_followup_stays_in_preclaim(sent, monkeypatch):
    """截圖重現：預審完成後問「試算額度可以理賠多少」，
    不得引用富邦美利大運美元壽險條款，須依保戶額度回答。"""
    monkeypatch.setattr(main.preclaim, "estimate_with_ai",
                        lambda sc, d, s="", **kw: {"procedure": "腹腔鏡手術",
                                                   "estimate": kw.get("rule_estimate", ""),
                                                   "points": ["重點"]})
    # 先前鎖定美元壽險（截圖中誤引用的來源）
    main.registry.set_user_policy("U1", "fubon_usd_life_2026")
    run(text_event("理賠預審"))
    run(text_event("情境：住院＋手術"))
    run(text_event("預計做腹腔鏡膽囊切除，住2天，自費約6萬"))
    assert isinstance(sent[2][0], FlexMessage)
    assert "大概可申請" in all_text(sent[2])
    run(text_event("試算額度可以理賠多少"))
    reply = all_text(sent[3])
    assert "大概可申請" in reply
    assert "大概可申請：約 64,000 元" in reply
    assert "美利大運" not in reply and "喪葬" not in reply and "查詢依據" not in reply


def test_amount_question_outside_preclaim_uses_coverage(sent):
    main.registry.set_user_policy("U1", "fubon_usd_life_2026")
    run(text_event("住院手術可以賠多少？自費約6萬，住2天"))
    reply = all_text(sent[0])
    assert "大概可申請" in reply and "美利大運" not in reply


def test_explicit_product_question_still_terms_qa(sent):
    run(text_event("國泰真康順手術賠多少？"))
    assert sent[0][0].text.startswith("📌 查詢依據：【國泰人壽")


def test_normal_terms_question_unaffected(sent):
    run(text_event("富邦愛實在的等待期呢？"))
    assert "查詢依據" in sent[0][0].text


def test_estimate_prompt_carries_actual_limits(monkeypatch):
    captured = {}

    class FakeResp:
        text = '{"procedure":"手術","estimate":"NT$ 999萬","points":["依實支限額30萬元申請"]}'

    monkeypatch.setattr(preclaim.config, "gemini_configured", lambda: True)
    monkeypatch.setattr(preclaim.config, "generate_content",
                        lambda prompt, config=None: captured.update(prompt=prompt) or FakeResp())
    calc = calculate(ROWS, "住院＋手術", "住2天，自費約6萬")
    from app.preclaim_calc import coverage_prompt_text
    est = preclaim.estimate_with_ai(
        "住院＋手術", "住2天，自費約6萬",
        coverage_text=coverage_prompt_text(calc),
        rule_estimate=calc.estimate_text)
    assert "30 萬元" in captured["prompt"]
    assert est["estimate"] == calc.estimate_text  # AI 不得改金額


def test_no_gemini_rule_estimate(monkeypatch):
    monkeypatch.setattr(preclaim.config, "gemini_configured", lambda: False)
    calc = calculate(ROWS, "住院＋手術", "住2天，自費約6萬")
    est = preclaim.estimate_with_ai("住院＋手術", "住2天，自費約6萬",
                                    rule_estimate=calc.estimate_text,
                                    rule_points=calc.lines)
    assert est["estimate"] == "約 64,000 元"
    assert any("實支實付" in p for p in est["points"])
