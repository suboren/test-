"""AI 改寫結果的安全檢查（D1）：數字必須都來自試算結果，且不可有保證用語。"""
from __future__ import annotations
import re

FORBIDDEN = ("一定會賠", "全額理賠", "全額給付", "保證理賠", "百分之百", "100%理賠",
             "推薦", "最划算", "CP值", "CP 值", "建議您購買", "建議購買")

_NUM = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(萬)?")


def extract_numbers(text: str) -> list[int]:
    nums = []
    for m in _NUM.finditer(text):
        v = float(m.group(1).replace(",", ""))
        if m.group(2):
            v *= 10_000
        nums.append(int(round(v)))
    return nums


def check(text: str, allowed: set[int], clause_refs: set[str]) -> list[str]:
    problems = []
    clause_nums = set()
    for c in clause_refs:
        clause_nums |= set(extract_numbers(c))      # 「第 12 條」裡的 12 不算金額
    for n in extract_numbers(text):
        if n not in allowed and n not in clause_nums:
            problems.append(f"出現不在試算結果中的數字 {n}")
    for w in FORBIDDEN:
        if w in text:
            problems.append(f"出現禁用字眼「{w}」")
    return problems
