"""報表匯入工具與彙總 meta：合成數字，不含個人資料。"""
import importlib.util
from pathlib import Path

from app import benefit_summary as bs_mod
from app import checkup_chart
from app.policy_analytics import UserPolicySummary

_spec = importlib.util.spec_from_file_location(
    "import_benefit_report",
    Path(__file__).resolve().parent.parent / "tools" / "import_benefit_report.py")
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

SYNTHETIC_MD = """# 報表
## 第 1 頁｜生命資產表
### 身故保障
| 保障項目 | 額度 |
| --- | --- |
| 一般身故(完全失能) | 500萬 |
| 意外身故(完全失能) | 800萬 |
| 癌症身故(完全失能) | 600萬 |
### 意外保障
| 保障項目 | 額度 |
| --- | --- |
| 意外失能 | 10~100萬 |
| 意外住院日額 | 1,000元~2,000元 |
| 失能扶助金(每月) | 1~2萬 |
### 長期照護
| 保障項目 | 額度 |
| --- | --- |
| 失能保險金(一次) | 5~50萬 |
| 失能扶助金(每月) | 0.5~1萬 |
### 醫療實支實付
| 保障項目 | 額度 |
| --- | --- |
| 醫院雜費限額 | 20萬 |
### 癌症保障
| 保障項目 | 額度 |
| --- | --- |
| 初次罹患重度 | 50萬 |
| 住院日額 | 2,000元 |
### 住院日額合計
| 保障項目 | 額度 |
| --- | --- |
| 疾病給付 | 3,000元~0.5 萬/天 |
## 第 2 頁｜保單明細表
### 保單 01｜甲人壽
- 合計：美元100元
### 保單 02｜乙人壽
- 合計：新台幣10,000元
- 新台幣年繳總保費：10,000元 | 美元年繳總保費：100元 | 澳幣年繳總保費：0元
- 年繳保費(台幣)：13,200元
"""


def test_parse_report_headlines_and_meta():
    summary, info = tool.parse_report(SYNTHETIC_MD)
    assert info["policy_count"] == 2
    assert info["annual_premium_twd"] == 13200
    assert info["implied_usd_rate"] == 32.0
    assert summary.headline("身故保障").amount == 5_000_000
    assert summary.headline("意外保障").amount == 8_000_000
    assert summary.headline("癌症保障").amount == 500_000
    assert summary.headline("醫療實支").amount == 200_000
    daily = {i.label: i for i in summary.items if i.unit == "daily"}
    assert daily["疾病住院日額合計"].amount_min == 3000
    assert daily["疾病住院日額合計"].amount_max == 5000
    monthly = {i.label: i for i in summary.items if i.unit == "monthly"}
    assert monthly["意外失能扶助金(每月)"].category == "意外保障"
    assert monthly["長期照護失能扶助金(每月)"].category == "長期照護"


def test_filing_text_round_trip():
    summary, _ = tool.parse_report(SYNTHETIC_MD)
    text = tool.filing_text(summary)
    rt = bs_mod.parse_benefit_summary_text(text.split("\n", 1)[1], "U1")
    assert len(rt.items) == len(summary.items)
    assert rt.annual_premium_twd == 13200
    assert rt.policy_count == 2
    assert rt.headline("身故保障").amount == 5_000_000


def test_meta_dict_round_trip_and_old_format_compat():
    bs = bs_mod.parse_benefit_summary_text(
        "保單張數 3張\n年繳保費 12,345元\n一般身故 100萬", "U1")
    assert bs.policy_count == 3 and bs.annual_premium_twd == 12345
    restored = bs_mod.BenefitSummary.from_dict(bs.to_dict(), "U1")
    assert restored.policy_count == 3
    old = bs_mod.BenefitSummary.from_dict(
        {"items": [{"label": "一般身故", "amount_min": 1000000}]}, "U1")
    assert old.annual_premium_twd is None and old.policy_count is None


def test_chart_kpi_prefers_report_premium():
    s = UserPolicySummary(user_id="U1", matched_rows=4, policy_count=2,
                          estimated_annual_premium=10100)
    s.benefit_summary = bs_mod.parse_benefit_summary_text(
        "保單張數 2張\n年繳保費 13,200元\n一般身故 500萬", "U1")
    bubble = checkup_chart.build_checkup_chart_bubble(s)
    texts = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "text":
                texts.append(node.get("text", ""))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(bubble)
    assert any("13,200" in t for t in texts)
    assert not any("10,100" in t for t in texts)


def test_supplement_from_analysis_total_and_yearly_unit():
    md = SYNTHETIC_MD + """
## 第 8 頁｜保障分析表
| 保障項目 | 保單 01 | 新光小計 | 合計 |
| --- | --- | --- | --- |
### 長期照護
| 保障項目 | 保單 01 | 新光小計 | 合計 |
| --- | --- | --- | --- |
| 完全失能扶助金(每年) | 12萬 | 12萬 | 12萬 |
### 意外保障
| 保障項目 | 保單 01 | 新光小計 | 合計 |
| --- | --- | --- | --- |
| 意外脫臼 | 1～3萬 | 1～3萬 | 1～3萬 |
| 一般身故終身保障 | 900萬 | 900萬 | 900萬 |
"""
    summary, _ = tool.parse_report(md)
    by_label = {i.label: i for i in summary.items}
    yearly = by_label["長期照護完全失能扶助金(每年)"]
    assert yearly.unit == "yearly" and yearly.amount == 120_000
    assert yearly.category == "長期照護"
    assert by_label["意外脫臼"].amount_max == 30_000
    # 不同口徑的終身保障不補，headline 仍為一般身故
    assert summary.headline("身故保障").amount == 5_000_000
    rt = bs_mod.parse_benefit_summary_text(
        tool.filing_text(summary).split("\n", 1)[1], "U1")
    assert len(rt.items) == len(summary.items)
    assert {i.label: i.unit for i in rt.items}[
        "長期照護完全失能扶助金(每年)"] == "yearly"
