"""v3 規格第11節驗收（階段1-3合併版）。"""
import json
import random
import time

from app.product_compare import handler as h
from app.product_compare.catalog import load_products, pick_for_scenario
from app.product_compare.flex import DISCLAIMER
from app.product_compare.models import ProductType, validate_product

DATA = "data/compare_products.json"


def _texts(msgs):
    return json.dumps([m.to_dict() for m in msgs], ensure_ascii=False)


def test_11_1_data_rules():
    ok, rejected = load_products(DATA)
    assert len(ok) == 4 and len(rejected) == 4  # 初期可用4款
    for p in ok:
        assert validate_product(p) == []
        assert p.insurer not in p.name
        assert p.on_sale and p.reviewed_by and p.data_updated_at
    # 真漾心安修正為日額型；故意改實支必被擋
    zy = h.BY_ID["cathay_zhenyang_agh"]
    assert zy.type == ProductType.DAILY_HOSPITAL
    assert zy.payout_mode.value == "fixed_per_day"
    import copy
    bad = copy.deepcopy(zy)
    bad.type = ProductType.REIMBURSEMENT
    assert validate_product(bad)
    # approved 標註已修正
    approved = json.load(open("data/approved_products.json", encoding="utf-8"))
    hit = [p for p in approved if "真漾心安" in p["raw_name"]][0]
    assert "實支實付" not in hit["benefit_tags"]
    assert "住院日額" in hit["benefit_tags"]


def test_11_2_entry_and_scenarios():
    msgs = h.entry_messages("UT1")
    assert "你最擔心哪一種情況" in msgs[0].text
    labels = [i.action.label for i in msgs[0].quick_reply.items]
    assert labels == ["住院手術怕自費太貴", "住院請假怕沒收入",
                      "怕得大病要一大筆錢", "不確定，幫我分辨", "其他類型"]
    # 其他類型接312款類別卡
    other = h.handle("UT1", {"action": ["compare_scenario"], "sc": ["other"]})
    assert "共 312 款" in _texts(other)
    # 每路最多3款、不同公司、免責+隨機註記可見
    msgs = h.handle("UT1", {"action": ["compare_scenario"],
                            "sc": ["reimbursement"]})
    s = _texts(msgs)
    assert DISCLAIMER in s and "非推薦排序" in s
    picks = pick_for_scenario(h.PRODUCTS, ProductType.REIMBURSEMENT,
                              rng=random.Random(1))
    assert len(picks) <= 3
    assert len({p.insurer for p in picks}) == len(picks)
    # 大病先說明卡；空狀態（重大傷病/疾病尚無收錄）
    crit = h.handle("UT1", {"action": ["compare_scenario"], "sc": ["critical"]})
    assert "重大傷病證明" in _texts(crit) and "特定疾病" in _texts(crit)
    empty = h.handle("UT1", {"action": ["compare_scenario"],
                             "sc": ["critical_illness_nhi"]})
    assert "尚未收錄" in _texts(empty)
    # 日額只有1款誠實標示
    daily = h.handle("UT1", {"action": ["compare_scenario"],
                             "sc": ["daily_hospital"]})
    assert "只收錄 1 款" in _texts(daily)


def test_11_2_quiz_and_nav_and_timeout():
    h.reset_session("UT2")
    h.handle("UT2", {"action": ["compare_scenario"], "sc": ["unsure"]})
    h.handle("UT2", {"action": ["compare_quiz"], "a": ["income"]})
    h.handle("UT2", {"action": ["compare_quiz"], "a": ["none"]})
    msgs = h.handle("UT2", {"action": ["compare_quiz"], "a": ["cheap"]})
    assert "為什麼" not in _texts(msgs)  # 說明原因文字本身
    assert "請假沒收入" in _texts(msgs) and "住院日額" in _texts(msgs)
    back = h.handle("UT2", {"action": ["compare_nav"], "to": ["back"]})
    assert "你最擔心哪一種情況" in back[0].text
    # 30分鐘逾時重置
    h._sessions["UT2"]["ts"] = time.time() - 31 * 60
    h._sessions["UT2"]["type"] = "daily_hospital"
    s = h._session("UT2")
    assert s["type"] is None and s["picks"] == []


def test_11_3_claim_examples():
    # 日額5天/15天雙情境、條號、無保證用語
    msgs = h.handle("UT3", {"action": ["compare_claim"],
                            "id": ["cathay_zhenyang_agh"]}, llm=None)
    s = _texts(msgs)
    assert "住院 5 天" in s and "住院 15 天" in s
    assert "5,000" in s and "15,000" in s and "第十二條" in s
    assert "原始條款參考（PDF）" in s
    for w in ("一定會賠", "全額理賠", "推薦", "最划算", "CP值"):
        assert w not in s.replace("非推薦排序", "")
    # AI輸出錯誤數字→退模板+audit
    before = len(h.AUDIT)
    msgs = h.handle("UT3", {"action": ["compare_claim"],
                            "id": ["cathay_hospital_2026"]},
                    llm=lambda prompt: "大概賠 999,999 元，一定會賠")
    s = _texts(msgs)
    assert "999,999" not in s and "80,000" in s
    assert len(h.AUDIT) == before + 1 and h.AUDIT[-1]["problems"]


def test_swap_and_premium_entry():
    h.handle("UT4", {"action": ["compare_scenario"], "sc": ["reimbursement"]})
    swap = h.handle("UT4", {"action": ["compare_swap"],
                            "id": ["cathay_hospital_2026"]})
    assert "挑另一款" in swap[0].text
    assert len(swap[0].quick_reply.items) <= 13
    # 保費：年齡區間→性別→premium_rates試算或誠實需試算
    m1 = h.handle("UT4", {"action": ["compare_premium"],
                          "id": ["cathay_zhenyang_agh"]})
    assert "年齡區間" in m1[0].text
    m2 = h.handle("UT4", {"action": ["compare_premium"],
                          "id": ["cathay_zhenyang_agh"], "band": ["30-39"]})
    assert "性別" in m2[0].text
    m3 = h.handle("UT4", {"action": ["compare_premium"],
                          "id": ["cathay_zhenyang_agh"], "band": ["30-39"],
                          "gender": ["F"]})
    assert ("參考保費" in m3[0].text or "暫無官方費率表" in m3[0].text)
    assert h.LIFF_URL is None
