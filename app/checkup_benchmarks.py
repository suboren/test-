"""保單健診判斷基準：直接下結論用的一般參考值（非保證、非投保建議）。

使用者要求健診不要模稜兩可：每個結論引用實際數字，對照下列基準
給明確判斷（不足/接近下限/達基準），並指出真正的問題排序。
"""
from typing import List, Optional, Tuple

# 一般參考基準（單位：元）
MEDICAL_BENCHMARK = (200_000, 300_000)      # 醫療實支雜費常見需求
CANCER_BENCHMARK = (1_000_000, 2_000_000)   # 癌症一次金常見額度
ACCIDENT_BENCHMARK = (1_000_000, 2_000_000)  # 意外身故/失能常見額度
LIFE_INCOME_MULTIPLE = (5, 10)              # 壽險以年收入倍數估算
PREMIUM_INCOME_RATIO = 0.10                 # 年繳保費佔年收入參考上限
MANY_POLICIES = 15                          # 保單張數過多、保障分散門檻

BENCHMARK_TEXT = (
    "一般參考（不是保證）：醫療住院自費收據核銷常見需要 20～30 萬元；"
    "癌症一次給一筆錢常見 100～200 萬元；意外身故/失能常見 100～200 萬元；"
    "壽險常見以年收入 5～10 倍估算家人生活費；"
    "年繳保費佔年收入約一成以內。"
)

# 禁止作為結論的空泛句式（prompt 與模板共用）
VAGUE_PHRASES = ["需確認", "建議檢視", "視情況", "值得留意", "提問方向"]


def verdict(amount: float, benchmark: Tuple[int, int]) -> str:
    """依基準給明確判斷，不用「可能/視情況」。"""
    low, high = benchmark
    if amount <= 0:
        return "完全沒有固定保額紀錄，這是缺口"
    if amount < low:
        return f"低於至少要有的 {low / 10000:.0f} 萬元，明顯不足"
    if amount < high:
        return f"在 {low / 10000:.0f}～{high / 10000:.0f} 萬元之間，僅達下限"
    return f"達到比較安心的 {high / 10000:.0f} 萬元以上，相對充足"


def deficit_ratio(amount: float, benchmark: Tuple[int, int]) -> float:
    """缺口嚴重度：0=達上限，越大越嚴重（用於真正的問題排序）。"""
    low, high = benchmark
    if amount >= high:
        return 0.0
    return (high - amount) / high


def life_verdict(amount: float) -> str:
    if amount <= 0:
        return "完全沒有壽險保額紀錄，家庭責任保障是缺口"
    # 無收入資料時用具體情境算術，不用模糊話帶過
    for income in (600_000, 1_000_000):
        multiple = amount / income
        if multiple < LIFE_INCOME_MULTIPLE[0]:
            return (f"以年收入 {income / 10000:.0f} 萬元計僅 {multiple:.1f} 倍，"
                    f"低於至少要有的 {LIFE_INCOME_MULTIPLE[0]} 倍，壽險額度偏低")
    return "以年收入 100 萬元計達 5 倍以上，壽險額度相對充足"


def rank_problems(categories: dict, policy_count: int,
                  annual_premium: float) -> List[Tuple[float, str]]:
    """真正的問題排序：回傳 (嚴重度, 問題標籤)，由嚴重到輕。"""
    def amt(cat: str) -> float:
        return float((categories.get(cat) or {}).get("numeric_sum") or 0)

    problems: List[Tuple[float, str]] = []
    medical = amt("醫療險")
    if deficit_ratio(medical, MEDICAL_BENCHMARK) > 0:
        problems.append((deficit_ratio(medical, MEDICAL_BENCHMARK) + 0.6,
                         "醫療保障不足"))
    life = amt("壽險 / 儲蓄")
    life_deficit = deficit_ratio(life, (3_000_000, 5_000_000))
    if life_deficit > 0:
        problems.append((life_deficit + 0.1, "壽險額度偏低"))
    cancer = amt("癌症 / 重大傷病")
    if deficit_ratio(cancer, CANCER_BENCHMARK) > 0:
        problems.append((deficit_ratio(cancer, CANCER_BENCHMARK), "癌症保障不足"))
    accident = amt("意外險")
    if deficit_ratio(accident, ACCIDENT_BENCHMARK) > 0:
        problems.append((deficit_ratio(accident, ACCIDENT_BENCHMARK),
                         "意外保障不足"))
    if policy_count >= MANY_POLICIES:
        problems.append((0.45, "保單張數多、保障分散"))
    if annual_premium >= 100_000 and policy_count >= MANY_POLICIES:
        problems.append((0.4, "保費結構分散、單張效益低"))
    return sorted(problems, reverse=True)
