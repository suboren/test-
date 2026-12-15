"""資料庫飛輪：sqlite 記憶體驗證 schema、事件計分、R02/R03/R05/R07。"""
from datetime import date, timedelta

import app.db as dbmod


def make_db():
    d = dbmod.Database("sqlite://")
    d.init()
    return d


def test_event_scoring_and_preclaim_claim():
    d = make_db()
    d.log_event("U1", "follow")
    actions = d.log_event("U1", "preclaim_queried", payload={"scenario": "住院＋手術"})
    with d.Session() as s:
        user = s.query(dbmod.User).filter_by(line_user_id="U1").one()
        assert user.lead_score == 35
        assert s.query(dbmod.ClaimRequest).count() == 1
        assert s.query(dbmod.AutomationRule).count() == 8
    assert actions == []  # 無業務員不推播


def test_r02_high_intent_notifies_agent_with_cooldown():
    d = make_db()
    with d.Session() as s:
        s.add(dbmod.Agent(name="顧問", agent_line_user_id="A1", referral_code="REF1"))
        s.commit()
    d.log_event("U1", "follow", payload={"referral_code": "REF1"})
    actions = d.log_event("U1", "ocr_uploaded")
    assert any(a["type"] == "notify_agent" and a["to"] == "A1" for a in actions)
    actions2 = d.log_event("U1", "ocr_uploaded")  # 冷卻期內不重複
    assert not any(a["type"] == "notify_agent" for a in actions2)


def test_cron_r05_billing_and_r07_dormant():
    d = make_db()
    d.log_event("U1", "follow")
    with d.Session() as s:
        user = s.query(dbmod.User).filter_by(line_user_id="U1").one()
        s.add(dbmod.Policy(owner_user_id=user.id, source_type="ocr_checkup",
                           insurer_name="新光人壽", product_name="測試醫療險",
                           next_billing_date=date.today() + timedelta(days=7)))
        user.last_active_at = dbmod._now() - timedelta(days=100)
        s.commit()
    actions = d.evaluate_cron_rules()
    texts = [a["text"] for a in actions]
    assert any("保費繳納" in t for t in texts)
    assert any("好久不見" in t for t in texts)
