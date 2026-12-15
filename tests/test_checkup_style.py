"""健診回答風格測試：直接判斷、引用數字對照基準、禁止空泛結論。"""
from app import checkup_benchmarks as bench
from app import checkup_guide, policy_checkup
from app.policy_analytics import UserPolicySummary


def sample_summary() -> UserPolicySummary:
    s = UserPolicySummary(user_id="U1", matched_rows=30, policy_count=23,
                          estimated_annual_premium=120942)
    s.coverage_by_category = {
        "癌症 / 重大傷病": {"numeric_sum": 1_800_000, "non_numeric_items": []},
        "意外險": {"numeric_sum": 1_631_000, "non_numeric_items": []},
        "醫療險": {"numeric_sum": 167_301,
                  "non_numeric_items": ["住院醫療（計畫二）"]},
        "壽險 / 儲蓄": {"numeric_sum": 1_478_000, "non_numeric_items": []},
        "其他 / 附約": {"numeric_sum": 500_000, "non_numeric_items": []},
    }
    return s


def test_prompts_forbid_vague_and_require_numbers():
    for text in (policy_checkup.CHECKUP_SYSTEM_INSTRUCTION,):
        assert "需確認" in text and "建議檢視" in text  # 明文禁止
        assert "真正的問題" in text
        assert "20～30 萬" in text and "100～200 萬" in text  # 基準
        assert "最後一行" in text  # 免責只放最後
    # 引導問答 prompt 同樣要求（檢查原始碼常數組合）
    import inspect
    src = inspect.getsource(checkup_guide.answer_question)
    assert "不要模稜兩可" in src and "BENCHMARK_TEXT" in src
    assert "具體下一步" in src


def test_medical_verdict_is_direct():
    ans = checkup_guide.rule_answer("medical", sample_summary())
    assert "明顯不足" in ans and "16.7 萬元" in ans
    assert "20～30 萬元" in ans  # 具體下一步額度
    assert "資料缺口" in ans and "計畫二" in ans  # 缺什麼、傳什麼補
    for vague in ("需確認", "建議檢視", "視情況"):
        assert vague not in ans
    assert ans.rstrip().endswith(checkup_guide.DISCLAIMER)


def test_gap_ranks_real_problems():
    ans = checkup_guide.rule_answer("gap", sample_summary())
    assert "真正的問題（依嚴重度）" in ans
    assert "1. 醫療保障不足" in ans  # 醫療 16.7 萬最嚴重排第一
    assert "壽險額度偏低" in ans
    assert "保單張數多" in ans


def test_premium_verdict_structure_not_total():
    ans = checkup_guide.rule_answer("premium", sample_summary())
    assert "23 張保單過多" in ans and "問題不在總額，在結構" in ans
    assert "佔 20.2%" in ans  # 年收 60 萬情境算術
    assert "資料缺口" in ans


def test_cancer_and_accident_verdicts():
    cancer = checkup_guide.rule_answer("cancer", sample_summary())
    assert "僅達下限" in cancer and "180.0 萬元" in cancer
    accident = checkup_guide.rule_answer("accident", sample_summary())
    assert "僅達下限" in accident and "163.1 萬元" in accident


def test_benchmark_helpers():
    assert "明顯不足" in bench.verdict(167_301, bench.MEDICAL_BENCHMARK)
    assert "缺口" in bench.verdict(0, bench.CANCER_BENCHMARK)
    assert "相對充足" in bench.verdict(2_500_000, bench.CANCER_BENCHMARK)
    assert "2.5 倍" in bench.life_verdict(1_478_000)
    ranked = bench.rank_problems(sample_summary().coverage_by_category, 23, 120942)
    assert ranked[0][1] == "醫療保障不足"
