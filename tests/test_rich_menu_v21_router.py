"""Rich Menu V2.1 後端相容層：Menu Registry、統一 Action Router、六格派送。

規格 LINE_BOT_RICH_MENU_V2.1_DEVELOPMENT_SPEC.md 第 2、4、6、6.4 節。
"""
import copy
import json
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage
from linebot.v3.webhooks import (
    GroupSource, MessageEvent, PostbackContent, PostbackEvent,
    TextMessageContent, UserSource,
)

import app.main as main
from app import claim_pack, menu_registry as reg
from app.flex_menus import (
    build_claim_guide_card, build_insurance_main_menu,
    build_my_policies_card, build_quick_reply,
)

USER = "U_RM"
SAMPLE_ROWS = [
    {"LINE User ID": USER, "保險公司": "國泰人壽", "保單號碼": "******1234",
     "險種名稱": "住院醫療附約", "主/附約": "附約", "保額/計畫別": "30萬元"},
    {"LINE User ID": USER, "保險公司": "國泰人壽", "保單號碼": "******1234",
     "險種名稱": "手術醫療附約", "主/附約": "附約", "保額/計畫別": "10萬元"},
    {"LINE User ID": USER, "保險公司": "富邦人壽", "保單號碼": "******5678",
     "險種名稱": "意外傷害保險", "主/附約": "主約", "保額/計畫別": "200萬元"},
]


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(main, "_record_contact", lambda u, c: None)
    monkeypatch.setattr(main, "_has_consent", lambda uid: True)
    monkeypatch.setattr(main, "_display_name", lambda api, event, uid: "小明")
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda uid: SAMPLE_ROWS)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main.preclaim.sessions.clear(USER)
    claim_pack.sessions.clear(USER)
    main.pending_contacts.discard(USER)
    yield out
    main.preclaim.sessions.clear(USER)
    claim_pack.sessions.clear(USER)
    main.pending_contacts.discard(USER)


_seq = [70000]


def _eid():
    _seq[0] += 1
    return f"rm{_seq[0]}"


def text_event(text, user=USER):
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text,
                                   quote_token="q"))


def postback_event(data, user=USER, source=None):
    return PostbackEvent(
        type="postback", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="t", delivery_context={"isRedelivery": False},
        source=source or UserSource(type="user", user_id=user),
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


# ---------------------------------------------------------------- Registry
def test_features_and_menus_authoritative():
    assert reg.FEATURES == {
        "advanced_menu": False, "premium_calculator": False,
        "claim_guide": True}
    assert [(m["label"], m["subtitle"], m["action"], m["slot"])
            for m in reg.MENUS] == [
        ("保單健診", "保障缺口一次看", "menu_checkup", "top_left"),
        ("理賠試算", "預估可理賠金額", "menu_claim_calc", "top_middle"),
        ("商品比較", "自選兩款並排比較", "menu_product_cmp", "top_right"),
        ("我的保單", "查詢明細・更新資料", "menu_my_policies", "bottom_left"),
        ("理賠指南", "申請流程・文件清單", "menu_claim_guide", "bottom_middle"),
        ("找顧問", "真人專業協助", "menu_advisor", "bottom_right"),
    ]
    # 規格 2.2 粉彩配色 + handler/icon 齊全
    assert [m["color"] for m in reg.MENUS] == [
        "#DFECE2", "#DCE9F5", "#E9E3F5", "#F6ECD5", "#F6E5D8", "#F3DFE7"]
    assert all(m["handler"] and m["icon"] for m in reg.MENUS)
    assert reg.validate_registry() == []


def test_build_rich_menu_payload_from_registry():
    payload = reg.build_rich_menu_payload()
    assert payload["size"] == {"width": 2500, "height": 1686}
    assert payload["selected"] is True
    assert payload["name"] == "main-richmenu-v2.1"
    assert payload["chatBarText"] == "功能選單"
    areas = payload["areas"]
    assert [a["bounds"] for a in areas] == [
        {"x": 0, "y": 0, "width": 833, "height": 843},
        {"x": 833, "y": 0, "width": 833, "height": 843},
        {"x": 1666, "y": 0, "width": 834, "height": 843},
        {"x": 0, "y": 843, "width": 833, "height": 843},
        {"x": 833, "y": 843, "width": 833, "height": 843},
        {"x": 1666, "y": 843, "width": 834, "height": 843},
    ]
    for area, menu in zip(areas, reg.MENUS):
        assert area["action"] == {
            "type": "postback", "label": menu["label"],
            "data": f"act={menu['action']}", "displayText": menu["label"]}
    # flag 關閉：主選單保費試算格不進 payload
    assert "menu_premium_calc" not in json.dumps(payload)


def test_validate_registry_catches_errors():
    dup = copy.deepcopy(reg.MENUS)
    dup[1]["action"] = dup[0]["action"]
    assert any("重複" in e for e in reg.validate_registry(menus=dup))

    missing_slot = copy.deepcopy(reg.MENUS)
    missing_slot[0]["slot"] = "top_middle"
    assert any("槽位" in e for e in reg.validate_registry(menus=missing_slot))

    # flag 關閉時把保費試算塞進六格必須被擋
    with_premium = copy.deepcopy(reg.MENUS)
    with_premium[4] = dict(reg.PREMIUM_MENU)
    errors = reg.validate_registry(menus=with_premium)
    assert any("premium_calculator" in e for e in errors)

    # flag 開啟時 payload 中下格換保費試算（指南仍可由其他入口進）
    payload = reg.build_rich_menu_payload(
        features={**reg.FEATURES, "premium_calculator": True})
    assert payload["areas"][4]["action"]["data"] == "act=menu_premium_calc"


# ---------------------------------------------------------------- parse_postback
@pytest.mark.parametrize("act", sorted(reg.CANONICAL_ACTIONS - set(reg.ACTION_REQUIRED_PARAMS)))
def test_parse_canonical_allowlist(act):
    action, params, error = reg.parse_postback(f"act={act}")
    assert (action, error) == (act, None)
    assert params == {"act": act}


@pytest.mark.parametrize("legacy,canonical", sorted(reg.LEGACY_ACTION_MAP.items()))
def test_parse_legacy_mapping(legacy, canonical):
    action, _params, error = reg.parse_postback(f"action={legacy}")
    assert (action, error) == (canonical, None)


@pytest.mark.parametrize("data", [
    "action=compare_scenario&sc=other",
    "action=compare_premium&id=p1&band=30&gender=M",
    "action=plan_answer&step=gender&value=female",
    "action=select_policy&policy_id=cathay_med_2025",
    "action=edu_menu",
])
def test_parse_detail_actions_not_intercepted(data):
    action, params, error = reg.parse_postback(data)
    assert action is None and error is None
    assert params["action"]


@pytest.mark.parametrize("data,error", [
    ("act=menu_unknown", "unknown_action"),
    ("act=", "unknown_action"),
    ("act=menu_checkup&act=menu_advisor", "duplicate_key"),
    ("action=edu_menu&action=edu_menu", "duplicate_key"),
    ("act=menu_checkup&action=edu_menu", "conflicting_action"),
    ("tab=tools", "missing_action"),
    ("act", "malformed"),
    ("", "empty"),
    (None, "empty"),
    ("act=" + "x" * 400, "too_long"),
])
def test_parse_rejects_bad_postback(data, error):
    action, _params, err = reg.parse_postback(data)
    assert action is None and err == error


# ---------------------------------------------------------------- 六格派送
def test_dispatch_checkup(sent, monkeypatch):
    """V2.1 §7.3：保單健診格先給入口卡，快速健診（免填個資）為預設。"""
    called = []
    monkeypatch.setattr(main, "_run_checkup",
                        lambda api, event, uid: called.append(uid))
    run(postback_event("act=menu_checkup"))
    card = all_text(sent)
    assert called == []
    assert "act=checkup_quick" in card and "act=checkup_saved" in card
    assert "身分證" in card  # 說明不必填姓名或身分證字號
    run(postback_event("act=checkup_saved"))
    assert called == [USER]
    # 舊「立即健診」按鈕維持直接用已建檔保單健診
    run(postback_event("action=run_policy_checkup"))
    assert called == [USER, USER]


def test_dispatch_checkup_group_and_no_consent(sent, monkeypatch):
    called = []
    monkeypatch.setattr(main, "_run_checkup",
                        lambda api, event, uid: called.append(uid))
    run(postback_event("act=checkup_saved",
                       source=GroupSource(type="group", group_id="G1")))
    assert called == [] and "私訊" in all_text(sent)
    monkeypatch.setattr(main, "_has_consent", lambda uid: False)
    run(postback_event("act=checkup_saved"))
    assert called == [] and "隱私告知" in all_text(sent)


def test_dispatch_claim_calc_and_consent_gate(sent, monkeypatch):
    run(postback_event("act=menu_claim_calc"))
    assert "理賠協助" in sent[0][0].text
    assert isinstance(sent[0][1], FlexMessage)  # 情境卡
    assert main.preclaim.sessions.get(USER) is not None
    main.preclaim.sessions.clear(USER)
    monkeypatch.setattr(main, "_has_consent", lambda uid: False)
    run(postback_event("act=menu_claim_calc"))
    assert "隱私告知" in all_text(sent[1:])
    assert main.preclaim.sessions.get(USER) is None


def test_dispatch_product_cmp(sent):
    run(postback_event("act=menu_product_cmp"))
    assert "你最擔心哪一種情況" in all_text(sent)


def test_dispatch_my_policies_card(sent):
    run(postback_event("act=menu_my_policies"))
    card = all_text(sent)
    assert "我的保單" in card and "小明" in card
    assert "已建檔明細 3 筆" in card
    assert "國泰人壽：2 筆" in card and "富邦人壽：1 筆" in card
    assert "act=menu_checkup" in card
    assert "action=sync_policies" in card
    assert "action=guide_upload_policy" in card
    assert '"text": "主選單"' in card


def test_dispatch_my_policies_empty_and_group(sent, monkeypatch):
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda uid: [])
    run(postback_event("act=menu_my_policies"))
    assert "查不到您的建檔保單" in all_text(sent)
    run(postback_event("act=menu_my_policies",
                       source=GroupSource(type="group", group_id="G1")))
    assert "私訊" in all_text(sent[1:])


def test_dispatch_claim_guide_card(sent):
    run(postback_event("act=menu_claim_guide"))
    card = all_text(sent)
    for word in ("理賠指南", "住院", "手術", "申請流程", "應備文件",
                 "診斷證明書", "各保險公司"):
        assert word in card, word
    assert "act=menu_claim_calc" in card
    assert "act=menu_advisor" in card
    assert "act=menu_clauses" in card
    assert "http" not in card  # 不捏造表單連結
    assert "理賠懶人包" not in card and "理賠預審" not in card


def test_dispatch_advisor(sent):
    run(postback_event("act=menu_advisor"))
    assert "方便聯繫的時段" in all_text(sent)
    assert main.pending_contacts.is_active(USER)


def test_dispatch_clauses_and_legacy_terms(sent):
    run(postback_event("act=menu_clauses"))
    run(postback_event("action=terms_query"))
    for msgs in sent:
        assert isinstance(msgs[-1], FlexMessage)  # 保單選擇器


def test_dispatch_premium_calc_flag_off_honest(sent):
    assert reg.FEATURES["premium_calculator"] is False
    run(postback_event("act=menu_premium_calc"))
    text = all_text(sent)
    assert "尚未開放" in text
    assert "30歲 男 比較住院日額" in text  # 商品比較內官方費率入口保留


def test_dispatch_flow_cancel_clears_sessions(sent):
    main.preclaim.sessions.start(USER)
    claim_pack.sessions.start(USER)
    run(postback_event("act=flow_cancel"))
    assert main.preclaim.sessions.get(USER) is None
    assert claim_pack.sessions.get(USER) is None
    assert "已取消" in all_text(sent)


def test_dispatch_policy_upload_uses_sync_handler(sent, monkeypatch):
    called = []
    monkeypatch.setattr(main, "_handle_agent_commands",
                        lambda api, event, uid, text: called.append(text) or True)
    run(postback_event("act=policy_upload"))
    run(postback_event("action=sync_policies"))  # 舊 action 相容
    assert called == ["同步保單", "同步保單"]


def test_unknown_act_friendly_recoverable(sent):
    run(postback_event("act=menu_nope"))
    run(postback_event("act=menu_checkup&act=menu_advisor"))  # 重複鍵
    run(postback_event("act=" + "x" * 400))  # 超長
    assert len(sent) == 3
    for msgs in sent:
        assert msgs and "主選單" in msgs[0].text
        qr = msgs[-1].quick_reply
        assert [i.action.data for i in qr.items][0] == "act=menu_checkup"


# ---------------------------------------------------------------- 舊 action 相容
def test_legacy_postbacks_dispatch(sent, monkeypatch):
    called = []
    monkeypatch.setattr(main, "_run_checkup",
                        lambda api, event, uid: called.append(uid))
    run(postback_event("action=run_policy_checkup"))
    assert called == [USER]

    for legacy in ("start_claim_assist", "start_preclaim", "claim_pack_start"):
        run(postback_event(f"action={legacy}"))
        assert main.preclaim.sessions.get(USER) is not None, legacy
        main.preclaim.sessions.clear(USER)

    run(postback_event("action=product_categories"))
    assert "你最擔心哪一種情況" in all_text(sent[-1:])

    run(postback_event("action=contact_advisor"))
    assert "方便聯繫的時段" in all_text(sent[-1:])


def test_detail_postback_still_works(sent):
    run(postback_event("action=compare_scenario&sc=other"))
    assert isinstance(sent[-1][0], FlexMessage)  # 312 款類別卡
    run(postback_event("action=edu_menu"))
    assert isinstance(sent[-1][-1], FlexMessage)


# ---------------------------------------------------------------- 文字指令
def test_new_text_commands(sent, monkeypatch):
    called = []
    monkeypatch.setattr(main, "_run_checkup",
                        lambda api, event, uid: called.append(uid))
    run(text_event("理賠試算"))
    assert main.preclaim.sessions.get(USER) is not None
    main.preclaim.sessions.clear(USER)

    run(text_event("理賠指南"))
    assert "理賠指南" in all_text(sent[-1:])
    run(text_event("商品比較"))
    assert "你最擔心哪一種情況" in all_text(sent[-1:])
    run(text_event("我的保單"))  # 不再直接健診，先出我的保單卡
    assert "已建檔明細 3 筆" in all_text(sent[-1:])
    assert called == []


def test_new_text_commands_not_eaten_by_session(sent):
    main.preclaim.sessions.start(USER)  # 理賠流程進行中
    run(text_event("理賠指南"))
    assert "理賠指南" in all_text(sent[-1:])
    run(text_event("我的保單"))
    assert "我的保單" in all_text(sent[-1:])
    run(text_event("商品比較"))
    assert "你最擔心哪一種情況" in all_text(sent[-1:])


def test_legacy_text_commands_retained(sent, monkeypatch):
    run(text_event("理賠預審"))
    assert "理賠協助" in sent[-1][0].text
    main.preclaim.sessions.clear(USER)

    run(text_event("條款查詢"))
    assert isinstance(sent[-1][-1], FlexMessage)

    run(text_event("找顧問"))
    assert "方便聯繫的時段" in all_text(sent[-1:])
    main.pending_contacts.discard(USER)

    run(text_event("主選單"))
    assert "act=menu_checkup" in all_text(sent[-1:])

    called = []
    monkeypatch.setattr(main, "_handle_agent_commands",
                        lambda api, event, uid, text: called.append(text) or True)
    # 同步保單文字走既有 agent 指令（session 外）
    run(text_event("同步保單"))
    assert called == ["同步保單"]


def test_check_my_coverage_text_retained(sent, monkeypatch):
    personal = []
    monkeypatch.setattr(main, "_handle_personal_query",
                        lambda api, event, uid, q: personal.append(q))
    run(text_event("查我的保障"))
    assert personal  # 維持個人保障直答，不改成健診/我的保單卡


# ---------------------------------------------------------------- 介面對齊
def test_quick_reply_main_menu_web_menu_aligned():
    qr = build_quick_reply()
    assert [i.action.data for i in qr.items] == [
        "act=menu_checkup", "act=menu_claim_calc",
        "act=menu_product_cmp", "act=menu_advisor"]
    assert [i.action.display_text for i in qr.items] == [
        "保單健診", "理賠試算", "商品比較", "找顧問"]
    assert all(i.action.type == "postback" for i in qr.items)

    menu = json.dumps(build_insurance_main_menu().contents.to_dict(),
                      ensure_ascii=False)
    for menu_def in reg.MENUS:
        assert f"act={menu_def['action']}" in menu
        assert menu_def["label"] in menu
    for retained in ("保單規劃", "保費體檢", "家庭保單", "條款查詢",
                     "同步保單", "隱私權", "刪除我的資料"):
        assert retained in menu, retained
    assert "理賠預審" not in menu and "理賠懶人包" not in menu

    assert main.WEB_MENU_ITEMS == [
        (m["emoji"], m["label"], m["subtitle"], m["color"]) for m in reg.MENUS]
    html = main.build_web_menu_html()
    for menu_def in reg.MENUS:
        assert menu_def["label"] in html and menu_def["subtitle"] in html
        assert menu_def["color"] in html


def test_cards_unit():
    empty = json.dumps(build_my_policies_card([]).contents.to_dict(),
                       ensure_ascii=False)
    assert "查不到您的建檔保單" in empty
    guide = json.dumps(build_claim_guide_card().contents.to_dict(),
                       ensure_ascii=False)
    assert "申請流程" in guide and "應備文件" in guide
