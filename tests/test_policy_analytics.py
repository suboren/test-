from app.policy_analytics import (
    _classify_coverage,
    _get_frequency_multiplier,
    format_user_summary_text,
    summarize_user_policies,
)

USER = "Uuser1"


def row(**kw):
    base = {
        "建檔時間": "2026-12-01 10:00:00",
        "LINE User ID": USER,
        "保險公司": "測試人壽",
        "保單號碼": "****1234",
        "生效日期": "2025/01/01",
        "繳別": "年繳",
        "總保費": "",
        "險種名稱": "",
        "主/附約": "主約",
        "保額/計畫別": "",
        "繳費年期": "20年期",
        "單項保費": "",
        "辨識備註": "",
    }
    base.update(kw)
    return base


def test_frequency_half_year_is_not_annual():
    assert _get_frequency_multiplier("半年繳") == (2, True)
    assert _get_frequency_multiplier("年繳") == (1, True)
    assert _get_frequency_multiplier("季繳") == (4, True)
    assert _get_frequency_multiplier("月繳") == (12, True)
    assert _get_frequency_multiplier("躉繳") == (0, True)
    assert _get_frequency_multiplier("其他") == (1, False)


def test_total_premium_not_double_counted_regardless_of_row_order():
    rows = [
        row(險種名稱="終身壽險", 總保費="30,000元", 單項保費=""),
        row(險種名稱="住院醫療附約", 總保費="30,000元", 單項保費="5,000元"),
        row(險種名稱="意外傷害附約", 總保費="30,000元", 單項保費="1,000元"),
    ]
    s = summarize_user_policies(rows, USER)
    assert s.estimated_annual_premium == 30_000
    assert s.policy_count == 1


def test_item_premiums_used_when_no_total_and_frequency_applied():
    rows = [
        row(繳別="月繳", 險種名稱="定期壽險", 單項保費="1,000"),
        row(繳別="月繳", 險種名稱="醫療附約", 單項保費="500"),
    ]
    assert summarize_user_policies(rows, USER).estimated_annual_premium == 1_500 * 12


def test_duplicate_upload_of_same_policy_counted_once():
    rows = [
        row(險種名稱="終身壽險", **{"保額/計畫別": "100萬元"}, 總保費="20000"),
        row(險種名稱="終身壽險", **{"保額/計畫別": "100萬元", "建檔時間": "2026-12-05 09:00:00"}, 總保費="20000"),
    ]
    s = summarize_user_policies(rows, USER)
    assert s.estimated_annual_premium == 20_000
    assert s.coverage_by_category["壽險 / 儲蓄"]["numeric_sum"] == 1_000_000


def test_single_premium_excluded_and_noted():
    s = summarize_user_policies([row(繳別="躉繳", 險種名稱="增額終身壽險", 總保費="1,000,000")], USER)
    assert s.estimated_annual_premium == 0
    assert any("躉繳" in n for n in s.premium_notes)


def test_daily_amount_and_plan_are_not_summed():
    rows = [
        row(險種名稱="住院醫療附約", **{"保額/計畫別": "日額2000元"}),
        row(險種名稱="實支實付醫療附約", **{"保額/計畫別": "計畫2"}),
        row(險種名稱="手術醫療附約", **{"保額/計畫別": "10萬元"}),
    ]
    bucket = summarize_user_policies(rows, USER).coverage_by_category["醫療險"]
    assert bucket["numeric_sum"] == 100_000
    assert len(bucket["non_numeric_items"]) == 2


def test_other_users_rows_ignored():
    rows = [row(險種名稱="終身壽險", 總保費="1000"), row(**{"LINE User ID": "Uother"}, 總保費="99999")]
    s = summarize_user_policies(rows, USER)
    assert s.matched_rows == 1
    assert s.estimated_annual_premium == 1000


def test_category_priority():
    assert _classify_coverage("防癌醫療終身保險", "主約") == "癌症 / 重大傷病"
    assert _classify_coverage("意外傷害醫療保險附約", "附約") == "意外險"
    assert _classify_coverage("真康順住院醫療終身保險", "主約") == "醫療險"


def test_summary_text_has_no_markdown():
    text = format_user_summary_text(summarize_user_policies([row(險種名稱="終身壽險", 總保費="1000")], USER))
    assert "**" not in text
    assert "推估總年繳保費" in text
