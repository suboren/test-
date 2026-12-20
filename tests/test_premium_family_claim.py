"""保費體檢/換約防呆、家庭保單關係網、理賠懶人包。"""
import json
from datetime import date
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage
from linebot.v3.webhooks import (
    MessageEvent, PostbackContent, PostbackEvent, TextMessageContent, UserSource,
)

import app.db as dbmod
import app.main as main
from app import claim_pack, family_policies, premium_checkup


def row(insurer="國泰人壽", policy_no="******1234", plan="住院醫療附約",
        plan_type="附約", amount="30萬元", premium="12000", freq="年繳"):
    return {"LINE User ID": "U1", "保險公司": insurer, "保單號碼": policy_no,
            "生效日期": "2020-01-01", "繳別": freq, "總保費": "",
            "險種名稱": plan, "主/附約": plan_type, "保額/計畫別": amount,
            "繳費年期": "20年", "單項保費": premium, "辨識備註": ""}


SAMPLE_ROWS = [
    row(plan="終身醫療保險", plan_type="主約", amount="10萬元", premium="60000"),
    row(policy_no="******5678", plan="還本型終身壽險", plan_type="主約",
        amount="50萬元", premium="80000"),
    row(policy_no="******9012", plan="實支實付住院醫療附約", amount="20萬元",
        premium="8000"),
    row(policy_no="******3456", insurer="富邦人壽", plan="實支實付醫療附約",
        amount="20萬元", premium="7000"),
    row(policy_no="******7890", insurer="富邦人壽", plan="意外傷害保險",
        amount="200萬元", premium="3000"),
]


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda uid: SAMPLE_ROWS)
    premium_checkup.health_sessions.clear("U1")
    family_policies.sessions.clear("U1")
    claim_pack.sessions.clear("U1")
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    yield out
    premium_checkup.health_sessions.clear("U1")
    family_policies.sessions.clear("U1")
    claim_pack.sessions.clear("U1")


_seq = [5000]


def text_event(text, user="U1"):
    _seq[0] += 1
    return MessageEvent(
        type="message", mode="active", timestamp=0,
        webhook_event_id=f"x{_seq[0]}", reply_token="t",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text,
                                   quote_token="q"))


def postback_event(data, user="U1"):
    _seq[0] += 1
    return PostbackEvent(
        type="postback", mode="active", timestamp=0,
        webhook_event_id=f"x{_seq[0]}", reply_token="t",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data))


def run(event):
    main._dispatch(SimpleNamespace(), SimpleNamespace(), event)


def all_text(sent):
    parts = []
    for msgs in sent:
        for m in msgs:
            if isinstance(m, FlexMessage):
                parts.append(json.dumps(m.contents.to_dict(), ensure_ascii=False))
            else:
                parts.append(getattr(m, "text", ""))
    return "\n".join(parts)


# ---------------------------------------------------------------- 保費體檢
def test_redundancy_detection_flags():
    report = premium_checkup.analyze(SAMPLE_ROWS)
    flags = "\n".join(f for i in report.items for f in i.flags)
    assert "終身醫療" in flags
    assert "還本/儲蓄型" in flags
    assert "重複醫療保障" in flags
    assert report.candidate_premium > 0
    # 保費佔比 vs 保額佔比有算出來
    whole_life_medical = next(i for i in report.items if "終身醫療" in i.plan_name)
    assert whole_life_medical.premium_share > whole_life_medical.coverage_share


def test_opportunity_cost_math():
    assert premium_checkup.opportunity_cost(10000, 10, 0) == 100000
    fv = premium_checkup.opportunity_cost(10000, 10, 0.05)
    assert 125000 < fv < 126000  # 年金終值
    report = premium_checkup.analyze(SAMPLE_ROWS)
    text = premium_checkup.format_report_text(report)
    assert "省下來的錢" in text and "非保證" in text
    assert "不推薦特定投資商品" in text


def test_premium_checkup_no_data_guides_upload():
    text = premium_checkup.format_report_text(premium_checkup.analyze([]))
    assert "查不到" in text and "同步保單" in text


def test_health_check_blocks_when_condition():
    text = premium_checkup.evaluate_health({"chronic", "nodule"})
    assert "切勿先解約" in text and "空窗期" in text
    assert "保留舊單" in text


def test_health_check_clear_gives_steps():
    text = premium_checkup.evaluate_health(set())
    assert "先投保新保單" in text and "等待期" in text
    assert "再辦舊單解約" in text


def test_premium_flow_and_health_toggle(sent):
    run(text_event("保費體檢"))
    assert "先看結論" in all_text(sent)
    run(postback_event("action=premium_health_check"))
    assert "健康告知檢核" in all_text(sent)
    run(postback_event("action=health_toggle&item=chronic"))
    run(postback_event("action=health_done"))
    assert "先不要解舊單" in all_text(sent)
    # 全否路徑
    run(postback_event("action=premium_health_check"))
    run(postback_event("action=health_none"))
    assert "健康檢核" in all_text(sent)


def test_premium_requires_consent(sent):
    run(text_event("保費體檢", user="U_NEW_PREMIUM"))
    assert "同意" in all_text(sent)
    assert "先看結論" not in all_text(sent)


# ---------------------------------------------------------------- 家庭保單
def test_parse_member_input():
    parsed = family_policies.parse_member_input(
        "新增家人 配偶 小美 1990-05-01 主要收入者")
    assert parsed.relation == "配偶" and parsed.name == "小美"
    assert parsed.birth_date == date(1990, 5, 1)
    assert parsed.is_primary_earner is True
    parsed2 = family_policies.parse_member_input("新增家人 子女 小明 107/03/02")
    assert parsed2.birth_date == date(2018, 3, 2)
    assert family_policies.parse_member_input("新增家人 朋友 阿華") is None


def _member(mid="m1", relation="子女", name="小明", earner=False):
    return {"id": mid, "relation": relation, "name": name,
            "birth_date": date(2018, 3, 2), "is_primary_earner": earner}


def _policy(member_id="m1", applicant="本人", product="住院醫療附約",
            category="medical", amount="20萬元", policy_no="******1111"):
    return {"id": "p1", "insured_member_id": member_id,
            "insurer_name": "國泰人壽", "product_name": product,
            "product_category": category, "policy_number_masked": policy_no,
            "coverage_summary_json": {"sum_insured": amount,
                                      "applicant_label": applicant}}


def test_waiver_risk_parent_child():
    risks = family_policies.waiver_risks([_member()], [_policy()])
    assert len(risks) == 1
    assert "豁免" in family_policies.format_overview_text([_member()], [_policy()])
    # 有豁免附約同保單 → 不再警告
    waiver = _policy(product="要保人豁免保費附約", category="medical", amount="")
    assert family_policies.waiver_risks([_member()], [_policy(), waiver]) == []
    # 要保人=被保險人本人 → 無風險
    assert family_policies.waiver_risks(
        [_member()], [_policy(applicant="小明")]) == []


def test_family_overview_gaps():
    members = [_member("m2", "配偶", "小美", earner=True)]
    policies = [_policy(member_id="m2", applicant="本人",
                        product="意外傷害保險", category="accident",
                        amount="50萬元")]
    text = family_policies.format_overview_text(members, policies)
    assert "全家保障" in text
    assert "配偶 小美" in text and "主要收入者" in text
    assert "缺口" in text and "壽險" in text


def test_family_db_member_assign_and_delete():
    d = dbmod.Database("sqlite://")
    d.init()
    member = d.add_household_member("U1", "子女", "小明", date(2018, 3, 2))
    assert member and d.household_members("U1")[0]["name"] == "小明"
    with d.Session() as s:
        user = s.query(dbmod.User).filter_by(line_user_id="U1").one()
        s.add(dbmod.Policy(
            id="pol1", owner_user_id=user.id, source_type="ocr_checkup",
            insurer_name="國泰人壽", product_name="住院醫療附約",
            policy_number_masked="******1111", product_category="medical",
            coverage_summary_json={"sum_insured": "20萬元"}))
        s.commit()
    assert d.assign_policy_insured("U1", "pol1", member["id"],
                                   applicant_label="本人")
    policies = d.user_policies("U1")
    assert policies[0]["insured_member_id"] == member["id"]
    assert policies[0]["coverage_summary_json"]["applicant_label"] == "本人"
    # 別人的保單不能歸戶
    assert not d.assign_policy_insured("U2", "pol1", member["id"])
    counts = d.delete_user_data("U1")
    assert counts["household_members"] == 1
    assert d.household_members("U1") == []


def test_family_flow_add_and_overview(sent, monkeypatch):
    d = dbmod.Database("sqlite://")
    d.init()
    monkeypatch.setattr(main, "flywheel_db", d)
    run(text_event("新增家人 子女 小明 2018-03-02"))
    assert "已新增家人" in all_text(sent)
    run(text_event("家庭保單"))
    assert "先看結論" in all_text(sent)


# ---------------------------------------------------------------- 理賠懶人包
def test_claim_pack_matching_and_documents():
    pack = claim_pack.build_pack(
        SAMPLE_ROWS, "腹腔鏡膽囊切除手術、住院 3 天、自費約 6 萬")
    assert pack.info.surgery_terms
    assert pack.info.hospital_days == 3
    assert pack.calc.items  # 比對到醫療保單
    text = claim_pack.format_pack_text(pack)
    assert "可以申請的保險公司" in text
    assert "診斷證明書正本" in text and "存摺影本" in text
    assert "手術完整名稱" in text and "住院起訖日期" in text
    assert "2 年" in text and "保險法第 65 條" in text
    assert "不實內容" in text


def test_claim_pack_accident_keywords():
    pack = claim_pack.build_pack(SAMPLE_ROWS, "車禍骨折、住院 5 天")
    text = claim_pack.format_pack_text(pack)
    assert "意外事故發生日期" in text
    assert "報案紀錄" in text


def test_claim_pack_flow_text(sent):
    # V2.1：理賠懶人包先出理賠指南卡，點/打理賠試算才進試算＋文件流程
    run(text_event("理賠懶人包"))
    assert "理賠指南" in all_text(sent)
    assert "act=menu_claim_calc" in all_text(sent)
    run(text_event("理賠試算"))
    run(text_event("膽囊切除手術、住院 3 天、自費約 6 萬"))
    text = all_text(sent)
    assert "大概可申請" in text and "先準備" in text


def test_claim_guide_public_but_calc_requires_consent(sent):
    # 指南是通用資訊不需同意；進理賠試算（用個人保單）才攔同意
    run(text_event("理賠懶人包", user="U_NEW_CLAIM"))
    assert "理賠指南" in all_text(sent)
    run(text_event("理賠試算", user="U_NEW_CLAIM"))
    assert "同意" in all_text(sent)


def test_menu_contains_new_entries(sent):
    run(text_event("主選單"))
    text = all_text(sent)
    assert "保費體檢" in text and "家庭保單" in text and "理賠試算" in text and "理賠指南" in text
