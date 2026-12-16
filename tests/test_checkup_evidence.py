from app import checkup_guide
from app.checkup_evidence import (
    EVIDENCE, all_evidence_text, evidence_lines, evidence_prompt_text,
    gap_formula_line, life_years_line)
from app.policy_analytics import UserPolicySummary


def make_summary():
    return UserPolicySummary(user_id="u1",
        policy_count=23, matched_rows=30, estimated_annual_premium=120942,
        coverage_by_category={
            "醫療險": {"numeric_sum": 167301, "non_numeric_items": []},
            "癌症 / 重大傷病": {"numeric_sum": 1800000, "non_numeric_items": []},
            "意外險": {"numeric_sum": 1631000, "non_numeric_items": []},
            "壽險 / 儲蓄": {"numeric_sum": 1478000, "non_numeric_items": []},
        })


def test_every_evidence_has_source_label():
    for category, items in EVIDENCE.items():
        assert items, category
        for figure, note, source in items:
            assert figure and note and source
            assert ("衛福部" in source or "主計總處" in source
                    or "台灣癌症基金會" in source
                    or "一般市場經驗區間" in source), source


def test_gap_formula_shows_arithmetic():
    line = gap_formula_line("醫療險", 167301, (200000, 300000))
    assert "200,000" in line and "167,301" in line and "32,699" in line
    assert "還差" in line
    assert "不缺" in gap_formula_line("癌症 / 重大傷病", 2500000, (1000000, 2000000))


def test_life_years_conversion():
    line = life_years_line(1478000)
    assert "889,000" in line and "1.7 年" in line and "主計總處" in line


def test_medical_answer_cites_evidence_and_formula():
    text = checkup_guide.rule_answer("medical", make_summary())
    assert "還差多少（算法）" in text and "32,699" in text
    assert "依據：" in text and "衛福部" in text
    assert "一般市場經驗區間" in text


def test_gap_and_evidence_answers():
    gap = checkup_guide.rule_answer("gap", make_summary())
    assert "還差多少（算法）" in gap and "能支撐家庭支出" in gap
    ev = checkup_guide.rule_answer("evidence", make_summary())
    assert "為什麼需要這個額度" in ev
    assert "台灣癌症基金會" in ev and "主計總處" in ev
    assert ("evidence", "為什麼需要這個額度？") in checkup_guide.QUESTIONS


def test_prompt_text_requires_citation():
    text = evidence_prompt_text()
    assert "標來源" in text and "至少要有的額度 - 現有保額" in text
    assert "衛福部" in all_evidence_text()
    assert evidence_lines("不存在的類別") == []
