"""保障彙總資料層：健診優先實際給付，無彙總標示保額加總口徑。"""
from app import benefit_summary as bs_mod
from app import checkup_chart
from app.policy_analytics import UserPolicySummary, format_user_summary_text

SAMPLE_TEXT = """一般身故 723.83萬
意外身故 1173.83萬
癌症身故 823.83萬
意外失能 40.5~360萬
重大燒燙傷 95萬
醫療限額實支 3萬
終身醫療住院日額 4000~9000/天
重大手術 10~16萬
醫療實支病房費 2500/天
醫療實支雜費限額 24萬
門診手術 23.9萬
住院手術 0.08~32萬
癌症初次重度 62萬
癌症手術 12萬
癌症住院日額 4000/天
重大疾病 42萬
重大傷病 31.5萬
特定傷病 92.75~125.5萬
長期照護失能一次金 3~60萬
長期照護每月 1.5~3萬
疾病住院日額合計 6500~11500/天
意外住院日額合計 9100~14100/天
癌症住院日額合計 10500~15500/天"""


def _summary(with_benefit=True):
    s = UserPolicySummary(user_id="U1", matched_rows=30, policy_count=23,
                          estimated_annual_premium=120942)
    s.coverage_by_category = {
        "壽險 / 儲蓄": {"numeric_sum": 1_378_000, "non_numeric_items": []},
        "意外險": {"numeric_sum": 1_631_000, "non_numeric_items": []},
        "醫療險": {"numeric_sum": 167_000, "non_numeric_items": []},
        "癌症 / 重大傷病": {"numeric_sum": 1_800_000, "non_numeric_items": []},
    }
    if with_benefit:
        s.benefit_summary = bs_mod.parse_benefit_summary_text(SAMPLE_TEXT, "U1")
    return s


def _texts(node):
    if isinstance(node, dict):
        if node.get("type") == "text":
            yield node.get("text", "")
        for v in node.values():
            yield from _texts(v)
    elif isinstance(node, list):
        for v in node:
            yield from _texts(v)


def test_parse_amounts_ranges_units():
    bs = bs_mod.parse_benefit_summary_text(SAMPLE_TEXT, "U1")
    by_label = {i.label: i for i in bs.items}
    assert by_label["一般身故"].amount_min == 7_238_300
    assert by_label["意外失能"].amount_max == 3_600_000
    assert by_label["疾病住院日額合計"].unit == "daily"
    assert by_label["疾病住院日額合計"].amount_max == 11_500
    assert by_label["長期照護每月"].unit == "monthly"
    assert by_label["醫療實支雜費限額"].category == "醫療實支"
    assert by_label["癌症初次重度"].category == "癌症保障"
    assert by_label["重大傷病"].category == "重大傷病"


def test_headlines_use_benefit_not_face_amount():
    bs = bs_mod.parse_benefit_summary_text(SAMPLE_TEXT, "U1")
    assert bs.headline("身故保障").amount == 7_238_300
    assert bs.headline("意外保障").amount == 11_738_300
    assert bs.headline("醫療實支").amount == 240_000
    assert bs.headline("癌症保障").amount == 620_000


def test_chart_shows_benefit_categories_and_daily():
    joined = "\n".join(_texts(checkup_chart.build_checkup_chart_bubble(_summary())))
    assert "依保障彙總（實際給付）" in joined
    assert "723.83 萬元" in joined and "1,173.83 萬元" in joined
    assert "醫療實支雜費限額 24 萬元" in joined
    assert "住院日額 / 月給付" in joined
    assert "6500" not in joined  # 日額以格式化金額呈現
    assert "6,500 元~11,500 元/天" in joined
    assert "137.8" not in joined  # 不再以保額加總當主數字


def test_chart_without_benefit_labels_face_amount_basis():
    joined = "\n".join(_texts(
        checkup_chart.build_checkup_chart_bubble(_summary(False))))
    assert "保額加總" in joined and "保障彙總建檔" in joined


def test_summary_text_basis():
    assert "實際給付口徑" in format_user_summary_text(_summary())
    text = format_user_summary_text(_summary(False))
    assert "保額」加總估算" in text


def test_roundtrip_dict():
    bs = bs_mod.parse_benefit_summary_text(SAMPLE_TEXT, "U1")
    again = bs_mod.BenefitSummary.from_dict(bs.to_dict(), "U1")
    assert len(again.items) == len(bs.items)
    assert again.headline("身故保障").amount == 7_238_300
