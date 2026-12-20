"""白話分層回覆 + 入口精簡 + 理賠協助合併。"""
import json
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage, TextMessage
from linebot.v3.webhooks import (
    MessageEvent, PostbackContent, PostbackEvent, TextMessageContent, UserSource,
)

import app.main as main
from app import claim_pack, insurance_education as edu, plain_reply, policy_planning as pp
from app import premium_checkup, product_catalog as pc
from app.checkup_evidence import gap_formula_line
from app.flex_menus import QUICK_REPLY_ITEMS, build_insurance_main_menu
from app.policy_analytics import UserPolicySummary
from app import checkup_guide

LIMIT = plain_reply.FIRST_TEXT_LIMIT


def _no_dup(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return len(lines) == len(set(lines))


def _no_jargon(text):
    return [w for w in plain_reply.BANNED_JARGON if w in text]


def test_plainify_and_money():
    out = plain_reply.plainify("實支實付與日額，風險轉嫁配置門檻基準下限")
    assert "實支實付（住院自費收據核銷）" in out
    assert "日額（住院一天給多少）" in out
    assert _no_jargon(out) == []
    assert plain_reply.money_wan(300000) == "30 萬"
    assert plain_reply.status_light(0.2)[0] == "🔴"
    assert plain_reply.status_light(0.8)[0] == "🟡"
    assert plain_reply.status_light(1.2)[0] == "🟢"


def test_first_layer_short_no_dup_no_jargon():
    plan = pp.build_plan({"gender": "female", "age": 45, "budget": 45000,
                          "family": "children", "existing": "none"})
    summary = UserPolicySummary(
        user_id="u", policy_count=3, matched_rows=3,
        estimated_annual_premium=50000,
        coverage_by_category={"醫療險": {"numeric_sum": 167301,
                                        "non_numeric_items": []}})
    report = premium_checkup.analyze([])
    texts = [
        pp.short_explanation(plan),
        checkup_guide.short_answer("gap", summary),
        checkup_guide.short_answer("medical", summary),
        edu.topic_short_text("without"),
        edu.concern_short_text("nhi"),
        premium_checkup.short_report_text(report),
        pc.comparison_summary_text("medical"),
    ]
    for text in texts:
        assert len(text) <= LIMIT, text
        assert _no_dup(text), text
        assert _no_jargon(text) == [], text
    # Gemini 一句 + 規則短版，不整段重複
    merged = pp.short_explanation(plan, "先補醫療最重要。")
    assert pp.rule_explanation(plan) not in merged
    assert "看為什麼" in merged and "看詳細說明" in merged


def test_cards_have_icons_status_bars_detail_buttons():
    plan = pp.build_plan({"gender": "male", "age": 35, "budget": 45000,
                          "family": "single", "existing": "none"})
    card = json.dumps(pp.build_plan_card(plan).contents.to_dict(),
                      ensure_ascii=False)
    assert "🔴" in card and "還差" in card
    assert "action=show_detail&kind=planning&layer=reason" in card
    assert "action=show_detail&kind=planning&layer=detail" in card
    assert '"height": "8px"' in card  # 橫條圖


def test_detail_store_layers_and_expiry():
    store = plain_reply.DetailStore(ttl_seconds=60)
    store.save("U", "planning", "保單規劃", reason="原因", detail="詳細")
    assert store.get("U", "planning") == ("保單規劃", "原因", "詳細")
    assert store.last_kind("U") == "planning"
    store.clear_user("U")
    assert store.get("U", "planning") is None


def test_quick_reply_four_and_menu_groups():
    assert [a for _l, a in QUICK_REPLY_ITEMS] == [
        "menu_checkup", "menu_claim_calc", "menu_product_cmp", "menu_advisor"]
    menu = json.dumps(build_insurance_main_menu().contents.to_dict(),
                      ensure_ascii=False)
    for group in ("我的保障", "規劃與商品", "理賠", "其他"):
        assert group in menu
    for label in ("保單健診", "我的保單", "保費體檢", "家庭保單", "保單規劃",
                  "商品比較", "為什麼需要保險", "理賠試算", "理賠指南",
                  "同步保單", "找顧問", "隱私權", "免責聲明", "刪除我的資料",
                  "清除記憶"):
        assert label in menu, label
    assert "理賠懶人包" not in menu and "理賠預審" not in menu


# ---------------------------------------------------------------- 流程
@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(main, "_record_contact", lambda u, c: None)
    monkeypatch.setattr(main, "_has_consent", lambda uid: True)
    monkeypatch.setattr(main.config, "gemini_configured", lambda: False)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main.preclaim.sessions.clear("U_PLAIN")
    claim_pack.sessions.clear("U_PLAIN")
    plain_reply.details.clear_user("U_PLAIN")
    yield out


_seq = [9000]


def text_event(text, user="U_PLAIN"):
    _seq[0] += 1
    return MessageEvent(
        type="message", mode="active", timestamp=0,
        webhook_event_id=f"p{_seq[0]}", reply_token="t",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text,
                                   quote_token="q"))


def postback_event(data, user="U_PLAIN"):
    _seq[0] += 1
    return PostbackEvent(
        type="postback", mode="active", timestamp=0,
        webhook_event_id=f"p{_seq[0]}", reply_token="t",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data))


def run(event):
    main._dispatch(SimpleNamespace(), SimpleNamespace(), event)


def all_text(sent):
    parts = []
    for msgs in sent:
        for m in msgs:
            parts.append(getattr(m, "text", "") or json.dumps(
                m.contents.to_dict(), ensure_ascii=False))
    return "\n".join(parts)


@pytest.mark.parametrize("cmd", ["理賠協助", "理賠預審"])
def test_claim_assist_old_commands_compatible(sent, cmd):
    run(text_event(cmd))
    assert "理賠協助" in sent[0][0].text
    assert isinstance(sent[0][1], FlexMessage)  # 情境卡
    main.preclaim.sessions.clear("U_PLAIN")


@pytest.mark.parametrize("cmd", ["理賠指南", "理賠懶人包"])
def test_claim_guide_commands_show_guide_card(sent, cmd):
    # V2.1：理賠懶人包改名理賠指南，先出指南卡，卡內按鈕進試算/文件流程
    run(text_event(cmd))
    assert isinstance(sent[0][0], FlexMessage)
    card = all_text(sent)
    assert "理賠指南" in card and "申請流程" in card and "應備文件" in card
    assert "act=menu_claim_calc" in card  # 可進理賠試算（試算後給文件清單）
    assert "act=menu_advisor" in card and "act=menu_clauses" in card
    assert main.preclaim.sessions.get("U_PLAIN") is None


def test_claim_assist_full_flow_calc_and_documents(sent, monkeypatch):
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda uid: [
        {"LINE User ID": uid, "保險公司": "國泰人壽", "保單號碼": "******1234",
         "險種名稱": "住院醫療附約", "主/附約": "附約",
         "保額/計畫別": "30萬元", "單項保費": "12000", "繳別": "年繳"}])
    run(text_event("理賠協助"))
    run(text_event("情境：住院＋手術"))
    run(text_event("膽囊切除手術、住院 3 天、自費約 6 萬"))
    text = all_text(sent)
    assert "大概可申請" in text          # 試算
    assert "先準備" in text and "診斷書" in text  # 文件清單
    assert "找顧問" in text              # 下一步
    # 詳細展開：文件/關鍵字完整版
    run(postback_event("action=show_detail&kind=claim_assist&layer=detail"))
    detail = all_text(sent[-1:])
    assert "診斷證明書" in detail or "文件" in detail
    main.preclaim.sessions.clear("U_PLAIN")


def test_claim_assist_direct_diagnosis_input(sent, monkeypatch):
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda uid: [])
    run(text_event("理賠懶人包"))  # 先指南卡
    run(postback_event("act=menu_claim_calc"))  # 點卡內理賠試算進流程
    run(text_event("車禍骨折、住院 5 天、自費 3 萬"))
    assert "大概可申請" in all_text(sent) or "查不到" in all_text(sent)
    main.preclaim.sessions.clear("U_PLAIN")


def test_detail_expansion_and_expired(sent):
    plain_reply.details.save("U_PLAIN", "planning", "保單規劃",
                             reason="🤔 原因層", detail="📖 詳細層")
    run(postback_event("action=show_detail&kind=planning&layer=reason"))
    assert "原因層" in sent[-1][0].text
    run(text_event("看詳細說明"))
    assert "詳細層" in sent[-1][0].text
    plain_reply.details.clear_user("U_PLAIN")
    run(postback_event("action=show_detail&kind=planning&layer=detail"))
    assert "已過期" in sent[-1][0].text
