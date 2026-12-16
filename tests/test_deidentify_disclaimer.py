"""去識別化遮罩、敏感文件阻擋、法律免責聲明。"""
from types import SimpleNamespace

import pytest
from linebot.v3.webhooks import (
    ImageMessageContent, MessageEvent, TextMessageContent, UserSource,
)

import app.config as config
import app.main as main
from app import deidentify, privacy
from app.insurance_ai import PolicyImageExtraction

_seq = [9000]


def _eid():
    _seq[0] += 1
    return f"dei{_seq[0]}"


def text_event(text, user="U1"):
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="rt", delivery_context={"isRedelivery": False}, source=UserSource(type="user", user_id=user),
        message=TextMessageContent(type="text", id="1", text=text, quote_token="q"))


def image_event(user="U1"):
    return MessageEvent(
        type="message", mode="active", timestamp=0, webhook_event_id=_eid(),
        reply_token="rt", delivery_context={"isRedelivery": False}, source=UserSource(type="user", user_id=user),
        message=ImageMessageContent(type="image", id="img1",
                                    content_provider={"type": "line"}, quote_token="q"))


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    main.event_dedupe.clear()
    main.question_dedupe.clear()
    return out


def run(event):
    main._dispatch(SimpleNamespace(),
                   SimpleNamespace(get_message_content=lambda message_id: b"img"),
                   event)


def all_text(sent):
    parts = []
    for msgs in sent:
        for m in msgs:
            parts.append(getattr(m, "text", "") or str(m.to_dict()))
    return "\n".join(parts)


# ---------------------------------------------------------------- 遮罩模式
@pytest.mark.parametrize("raw,kept", [
    ("身分證 A123456789", None),
    ("手機 0912-345-678", None),
    ("市話 02-2345-6789", None),
    ("信箱 wang@example.com", None),
    ("住台北市信義區松仁路100號", None),
    ("姓名：王小明", None),
    ("被保險人 陳美玲 住院", None),
])
def test_mask_patterns(raw, kept):
    out = deidentify.mask_text(raw)
    assert deidentify.MASKED in out
    for token in ("A123456789", "0912", "2345-6789", "wang@example",
                  "松仁路100號", "王小明", "陳美玲"):
        assert token not in out


def test_mask_policy_number_keeps_last4_and_amounts_untouched():
    out = deidentify.mask_text("保單號碼 123456789012，保額100萬元，年繳12,000元，2026年")
    assert "********9012" in out
    assert "100萬元" in out and "12,000元" in out and "2026年" in out


def test_mask_contents_recursion():
    from google.genai import types

    contents = [types.Content(role="user", parts=[
        types.Part.from_text(text="姓名：王小明，手機0912345678")]),
        "身分證 B223456789"]
    masked = deidentify.mask_contents(contents)
    blob = str(masked)
    assert "王小明" not in blob and "0912345678" not in blob
    assert "B223456789" not in blob


def test_generate_content_masks_before_gemini(monkeypatch):
    captured = {}

    class FakeModels:
        def generate_content(self, model, contents, config=None):
            captured["contents"] = contents
            return SimpleNamespace(text="ok")

    monkeypatch.setattr(config, "get_genai_client",
                        lambda: SimpleNamespace(models=FakeModels()))
    config.generate_content("姓名：王小明 保單 123456789012")
    assert "王小明" not in captured["contents"]
    assert "********9012" in captured["contents"]
    # 條款問答可關閉遮罩
    config.generate_content("條款問題 A123456789", deidentify=False)
    assert "A123456789" in captured["contents"]


# ---------------------------------------------------------------- 敏感文件
def test_sensitive_medical_photo_blocked(sent, monkeypatch):
    monkeypatch.setattr(main, "parse_policy_image", lambda b: PolicyImageExtraction(
        is_insurance_document=False, is_sensitive_medical_document=True))
    saved = []
    monkeypatch.setattr(main, "sheets_exporter",
                        SimpleNamespace(append_policy_extraction=lambda **kw: saved.append(kw) or 1))
    run(image_event())
    text = all_text(sent)
    assert "醫療敏感文件" in text and "理賠懶人包" in text
    assert saved == []  # 未建檔


def test_sensitive_keyword_in_notes_blocked(sent, monkeypatch):
    monkeypatch.setattr(main, "parse_policy_image", lambda b: PolicyImageExtraction(
        is_insurance_document=False, missing_or_blurry_notes="疑似診斷證明書"))
    run(image_event())
    assert "醫療敏感文件" in all_text(sent)


def test_claim_pack_session_certificate_not_blocked(sent, monkeypatch):
    main.claim_pack.sessions.start("U1")
    monkeypatch.setattr(main.claim_pack, "parse_certificate_image",
                        lambda b: "膽囊切除手術、住院 3 天")
    monkeypatch.setattr(main, "_load_user_policy_rows", lambda u: [])
    monkeypatch.setattr(main, "_record_contact", lambda u, c: None)
    try:
        run(image_event())
    finally:
        main.claim_pack.sessions.clear("U1")
    text = all_text(sent)
    assert "醫療敏感文件" not in text
    assert "膽囊切除" in text


# ---------------------------------------------------------------- 免責聲明
def test_disclaimer_command(sent):
    run(text_event("免責聲明"))
    text = all_text(sent)
    assert "法律免責聲明" in text
    assert "非理賠保證" in text or "非投保" in text


def test_privacy_card_upgraded():
    blob = str(privacy.build_privacy_card(consented=False).to_dict())
    assert "個資告知與免責聲明" in blob
    assert "請勿上傳身分證" in blob
    assert "去識別化" in blob
    assert "非理賠保證" in blob
    assert "請勿上傳身分證" in privacy.PRIVACY_NOTICE_TEXT


def test_upload_guide_teaches_masking():
    assert "塗掉" in deidentify.UPLOAD_GUIDE_TEXT
    assert "保障內容一覽表" in deidentify.UPLOAD_GUIDE_TEXT
    assert "不保存原圖" in deidentify.UPLOAD_GUIDE_TEXT
