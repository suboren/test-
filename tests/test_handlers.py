"""以假的 LINE API 與 Gemini 跑完整事件流程，確認各 handler 串接正確。"""
from types import SimpleNamespace

import pytest
from linebot.v3.messaging import FlexMessage
from linebot.v3.webhooks import (
    ImageMessageContent,
    MessageEvent,
    PostbackContent,
    PostbackEvent,
    TextMessageContent,
    UserSource,
)

import app.main as main
from app.insurance_ai import CoverageItem, PolicyImageExtraction


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    monkeypatch.setattr(main.registry, "get_policy_file", lambda pid: None)
    monkeypatch.setattr(main.registry, "_llm_route", lambda q, c: None)
    monkeypatch.setattr(
        main, "ask_insurance_question_with_history", lambda **kw: f"回答：{kw['question']}"
    )
    main.memory_manager.clear("U1")
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    main.registry._user_active_policy.clear()
    return out


_event_seq = [0]


def _next_event_id():
    _event_seq[0] += 1
    return f"e{_event_seq[0]}"


def text_event(text, user="U1"):
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_next_event_id(), reply_token="t",
        delivery_context={"isRedelivery": False}, source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text, quote_token="q"),
    )


def postback_event(data, user="U1"):
    return PostbackEvent(
        type="postback", mode="active", timestamp=0, webhook_event_id=_next_event_id(), reply_token="t",
        delivery_context={"isRedelivery": False}, source=UserSource(type="user", user_id=user),
        postback=PostbackContent(data=data),
    )


def run(event):
    main._dispatch(SimpleNamespace(), SimpleNamespace(get_message_content=lambda message_id: b"img"), event)


def test_menu_and_selector(sent):
    run(text_event("選單"))
    run(text_event("切換保單"))
    assert isinstance(sent[0][0], FlexMessage) and isinstance(sent[1][0], FlexMessage)


def test_question_without_policy_asks_to_select(sent):
    # 三份條款皆上架時，泛問先請使用者選保單，不猜測
    run(text_event("等待期幾天？"))
    assert len(sent[0]) == 1  # 一輪一包：提示文字併入選單卡
    assert "查詢依據" not in str(sent[0][0].to_dict())


def test_select_then_ask_shows_basis_and_records_memory(sent):
    run(postback_event("action=select_policy&policy_id=cathay_med_2025"))
    run(text_event("等待期幾天？"))
    assert "已為您鎖定商品" in sent[0][0].text
    assert sent[1][0].text.startswith("📌 查詢依據：【國泰人壽")
    assert len(main.memory_manager.get_history("U1")) == 2


def test_auto_switch_clears_memory(sent):
    run(postback_event("action=select_policy&policy_id=cathay_med_2025"))
    run(text_event("等待期幾天？"))
    run(text_event("富邦愛實在的等待期呢？"))
    assert sent[-1][0].text.startswith("🔄 已自動為您切換至：【富邦人壽")
    assert len(main.memory_manager.get_history("U1")) == 2  # 舊保單對話已清空


def test_clear_command(sent):
    main.memory_manager.append_turn("U1", "q", "a")
    run(text_event("清除記憶"))
    assert main.memory_manager.get_history("U1") == []


def test_contact_flow(sent, monkeypatch):
    recorded = []
    monkeypatch.setattr(main, "_record_contact", lambda u, c: recorded.append((u, c)))
    run(postback_event("action=contact_advisor"))
    run(text_event("平日晚上，想了解醫療險"))
    assert recorded == [("U1", "平日晚上，想了解醫療險")]
    run(text_event("等待期幾天？"))  # 之後恢復一般問答
    assert len(recorded) == 1


def test_checkup_without_sheets(sent):
    run(text_event("保單健診"))
    assert "尚未設定 Google Sheets" in sent[0][0].text


def test_image_flow_survives_sheet_failure(sent, monkeypatch):
    extraction = PolicyImageExtraction(
        is_insurance_document=True, insurer="測試人壽", policy_number="AB12345678",
        payment_frequency="年繳", total_premium="30,000元",
        coverages=[CoverageItem(plan_name="終身壽險", plan_type="主約", sum_insured="100萬元", payment_term="20年期")],
    )
    monkeypatch.setattr(main, "parse_policy_image", lambda b: extraction)

    class BrokenSheets:
        def append_policy_extraction(self, **kw):
            raise RuntimeError("quota")

    monkeypatch.setattr(main, "sheets_exporter", BrokenSheets())
    event = MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id="e", reply_token="t",
        delivery_context={"isRedelivery": False}, source=UserSource(type="user", user_id="U1"),
        message=ImageMessageContent(type="image", id="9", content_provider={"type": "line"}, quote_token="q"),
    )
    run(event)
    reply = sent[0][0].text
    assert "終身壽險" in reply and "******5678" in reply
    assert "寫入試算表失敗" in reply
    assert "AB12345678" not in reply


def test_duplicate_question_not_answered_twice(sent):
    run(text_event("新光等待期幾天？"))
    run(text_event("新光等待期幾天?"))  # 標點不同視為同一問題
    assert sent[0][0].text.startswith("📌 查詢依據")
    assert "剛剛回答過了" in sent[1][0].text
    # 不同使用者問同一問題不受影響
    run(text_event("新光等待期幾天？", user="U2"))
    assert sent[2][0].text.startswith("📌 查詢依據")


def test_duplicate_webhook_event_ignored(sent):
    event = text_event("選單")
    run(event)
    run(event)  # LINE 重送相同 webhook_event_id
    assert len(sent) == 1


def test_preclaim_flow(sent, monkeypatch):
    import app.preclaim as preclaim
    monkeypatch.setattr(main.preclaim, "estimate_with_ai",
                        lambda sc, d, s="", **kw: {"procedure": "腹腔鏡手術", "estimate": "NT$ 30,000 ～ 60,000",
                                             "points": ["重點一"]})
    monkeypatch.setattr(main, "_record_contact", lambda u, c: None)
    preclaim.sessions.clear("U1")
    run(text_event("理賠預審"))
    assert "理賠協助" in sent[0][0].text
    run(text_event("情境：住院＋手術"))
    assert "治療項目" in sent[1][0].text
    run(text_event("預計做腹腔鏡膽囊切除，住2天，自費約6萬"))
    assert isinstance(sent[2][0], FlexMessage)
    assert "大概可申請" in sent[2][1].text or "查不到" in sent[2][1].text
    assert isinstance(sent[2][2], FlexMessage)  # 文件清單卡
    assert "先準備" in sent[2][3].text
    run(text_event("查看診斷書重點翻譯"))
    assert isinstance(sent[3][1], FlexMessage)
    run(text_event("就醫與出院準備清單"))
    assert isinstance(sent[4][0], FlexMessage)
    preclaim.sessions.clear("U1")
