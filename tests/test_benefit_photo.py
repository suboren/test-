"""保障彙總截圖自動建檔：辨識→去識別化→存 DB（source=photo）→核對清單。

一般保單照片維持原流程；未同意隱私告知不辨識不建檔。
"""
from types import SimpleNamespace

import pytest
from linebot.v3.webhooks import (
    ImageMessageContent, MessageEvent, UserSource)

import app.main as main
from app import benefit_summary as bs_mod
from app.insurance_ai import BenefitItemExtraction, PolicyImageExtraction


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main, "_send", lambda api, event, msgs: out.append(msgs))
    monkeypatch.setattr(main, "_start_loading", lambda api, event: None)
    main.event_dedupe.clear()
    return out


_seq = [1000]


def image_event(user="U1"):
    _seq[0] += 1
    return MessageEvent(
        type="message", mode="active", timestamp=0,
        webhook_event_id=f"bp{_seq[0]}", reply_token="t",
        delivery_context={"isRedelivery": False},
        source=UserSource(type="user", user_id=user),
        message=ImageMessageContent(
            type="image", id="9", content_provider={"type": "line"},
            quote_token="q"))


def run(event):
    main._dispatch(SimpleNamespace(),
                   SimpleNamespace(get_message_content=lambda message_id: b"img"),
                   event)


def all_text(sent):
    return "\n".join(getattr(m, "text", "") for msgs in sent for m in msgs)


def _benefit_extraction():
    return PolicyImageExtraction(
        is_insurance_document=True, is_benefit_summary=True,
        benefit_items=[
            BenefitItemExtraction(label="一般身故", amount_min=7_238_300),
            BenefitItemExtraction(label="意外身故", amount_min=11_738_300),
            BenefitItemExtraction(label="意外失能", amount_min=405_000,
                                  amount_max=3_600_000),
            BenefitItemExtraction(label="醫療實支雜費限額", amount_min=240_000),
            BenefitItemExtraction(label="疾病住院日額合計", amount_min=6_500,
                                  amount_max=11_500, unit="daily"),
            BenefitItemExtraction(label="長期照護每月", amount_min=15_000,
                                  amount_max=30_000, unit="monthly"),
            # 個資項目必須被丟棄，不進 DB
            BenefitItemExtraction(label="身分證字號 A123456789", amount_min=1),
            BenefitItemExtraction(label="保單號碼 123456789012", amount_min=1),
            BenefitItemExtraction(label="姓名 王小明", amount_min=1),
        ])


def test_benefit_photo_saved_source_photo_and_confirm_list(sent, monkeypatch):
    monkeypatch.setattr(main, "parse_policy_image",
                        lambda b: _benefit_extraction())
    saved = {}
    monkeypatch.setattr(main.flywheel_db, "save_benefit_summary",
                        lambda uid, bs: saved.update(uid=uid, bs=bs) or True)
    sheets = []
    monkeypatch.setattr(main, "sheets_exporter", SimpleNamespace(
        append_policy_extraction=lambda **kw: sheets.append(kw) or 1))
    run(image_event())
    assert saved["uid"] == "U1"
    bs = saved["bs"]
    assert bs.source == "photo"
    labels = {i.label: i for i in bs.items}
    assert labels["一般身故"].amount_min == 7_238_300
    assert labels["意外失能"].amount_max == 3_600_000
    assert labels["疾病住院日額合計"].unit == "daily"
    assert labels["長期照護每月"].unit == "monthly"
    assert labels["醫療實支雜費限額"].category == "醫療實支"
    blob = str(bs.to_dict())
    assert "A123456789" not in blob and "123456789012" not in blob
    assert "王小明" not in blob
    assert sheets == []  # 不走保單明細建檔
    text = all_text(sent)
    assert "已依截圖建檔保障彙總 6 項" in text
    assert "請核對" in text and "723.83 萬元" in text
    assert "保單健診" in text


def test_benefit_photo_unreadable_not_saved(sent, monkeypatch):
    monkeypatch.setattr(main, "parse_policy_image", lambda b: PolicyImageExtraction(
        is_insurance_document=True, is_benefit_summary=True, benefit_items=[]))
    saved = []
    monkeypatch.setattr(main.flywheel_db, "save_benefit_summary",
                        lambda uid, bs: saved.append(bs) or True)
    run(image_event())
    assert saved == []
    assert "本次未建檔" in all_text(sent)


def test_benefit_photo_db_disabled_not_claimed_saved(sent, monkeypatch):
    monkeypatch.setattr(main, "parse_policy_image",
                        lambda b: _benefit_extraction())
    monkeypatch.setattr(main.flywheel_db, "save_benefit_summary",
                        lambda uid, bs: False)
    run(image_event())
    text = all_text(sent)
    assert "無法儲存" in text and "已依截圖建檔" not in text


def test_benefit_photo_requires_consent(sent, monkeypatch):
    called = []
    monkeypatch.setattr(main, "parse_policy_image",
                        lambda b: called.append(b) or _benefit_extraction())
    run(image_event(user="NEW_USER_NO_CONSENT"))
    assert called == []  # 未同意不辨識
    assert "隱私" in all_text(sent)


def test_normal_policy_photo_unchanged(sent, monkeypatch):
    from app.insurance_ai import CoverageItem
    extraction = PolicyImageExtraction(
        is_insurance_document=True, insurer="測試人壽",
        policy_number="AB12345678",
        coverages=[CoverageItem(plan_name="終身壽險", plan_type="主約",
                                sum_insured="100萬元", payment_term="20年期")])
    monkeypatch.setattr(main, "parse_policy_image", lambda b: extraction)
    saved_bs = []
    monkeypatch.setattr(main.flywheel_db, "save_benefit_summary",
                        lambda uid, bs: saved_bs.append(bs) or True)
    monkeypatch.setattr(main, "sheets_exporter", SimpleNamespace(
        append_policy_extraction=lambda **kw: 1))
    run(image_event())
    assert saved_bs == []
    assert "保單明細自動整理" in all_text(sent)


def test_from_extracted_sanitizes_amounts_and_units():
    bs = bs_mod.benefit_summary_from_extracted("U1", [
        {"label": "一般身故", "amount_min": -5},
        {"label": "意外身故", "amount_min": 10**12},
        {"label": "癌症初次重度", "amount_min": 620_000, "unit": "weird"},
        {"label": "住院日額", "amount_min": 3_000, "amount_max": 2_000},
    ])
    labels = {i.label: i for i in bs.items}
    assert set(labels) == {"癌症初次重度", "住院日額"}
    assert labels["癌症初次重度"].unit == "lump"
    assert labels["住院日額"].amount_min == 2_000
    assert labels["住院日額"].amount_max == 3_000
    assert bs.source == "photo"
