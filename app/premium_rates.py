"""官方費率表保費試算比較。

資料：data/rate_documents.json（raw_rate_documents）+
data/premium_rates.json（product_premium_rates），由
tools/crawl_rates.py 從保險公司官方 DM/費率表 PDF 解析建庫。
嚴禁捏造：只用 doc_type=FULL_TABLE 且 parse_status in
(parsed, approved) 的費率試算；SAMPLE_ONLY/NONE/needs_review
誠實標示「暫無官方費率表」，不內插、不猜測。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date
from pathlib import Path
from typing import Dict, List, Optional

from linebot.v3.messaging import FlexContainer, FlexMessage

from app import product_catalog

logger = logging.getLogger("insurance-line-bot")

BASE_DIR = Path(__file__).resolve().parent.parent
RATE_DOCS_PATH = BASE_DIR / "data" / "rate_documents.json"
RATES_PATH = BASE_DIR / "data" / "premium_rates.json"

COMPLIANCE = ("試算金額係依官方表定費率估算（標準體、未含轉帳／外溢折減），"
              "僅供參考；實際保費與能否承保仍以保險公司核保結果、"
              "現行條款及費率表為準。")
DEFAULT_FACTORS = {"semiannual": 0.52, "quarterly": 0.262, "monthly": 0.088}

_docs_cache: Optional[List[dict]] = None
_rates_cache: Optional[List[dict]] = None


def _load(path: Path) -> List[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else data.get("records", [])
    except Exception:
        logger.exception("讀取 %s 失敗", path.name)
        return []


def load_rate_documents() -> List[dict]:
    global _docs_cache
    if _docs_cache is None:
        _docs_cache = _load(RATE_DOCS_PATH)
    return _docs_cache


def load_rates() -> List[dict]:
    global _rates_cache
    if _rates_cache is None:
        _rates_cache = _load(RATES_PATH)
    return _rates_cache


def usable_doc_ids() -> set:
    return {d["id"] for d in load_rate_documents()
            if d.get("doc_type") == "FULL_TABLE"
            and d.get("parse_status") in ("parsed", "approved")}


# ---------- 保險年齡 ----------
def insurance_age(birth: date, on: date) -> int:
    """足歲；零數超過 6 個月進位，剛好 6 個月不進位。"""
    years = on.year - birth.year
    # 今年生日
    try:
        birthday = birth.replace(year=on.year)
    except ValueError:  # 2/29
        birthday = birth.replace(year=on.year, day=28)
    if on < birthday:
        years -= 1
        try:
            last_birthday = birth.replace(year=on.year - 1)
        except ValueError:
            last_birthday = birth.replace(year=on.year - 1, day=28)
    else:
        last_birthday = birthday
    # 零數是否超過 6 個月：last_birthday + 6 個月 < on
    month = last_birthday.month + 6
    year = last_birthday.year + (month - 1) // 12
    month = (month - 1) % 12 + 1
    day = min(last_birthday.day, [31, 29 if year % 4 == 0 and
              (year % 100 != 0 or year % 400 == 0) else 28,
              31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1])
    six_months = date(year, month, day)
    if on > six_months:
        years += 1
    return years


# ---------- 單位換算 ----------
def convert_rate(annual_rate: float, unit_basis: str,
                 target_basis: str, target_value: float) -> float:
    """把表定年繳換算到目標基準金額。

    unit_basis: PER_10000_SUM/PER_100000_SUM/PER_100_DAILY/
    PER_1000_DAILY/PER_100_SUM/PER_PLAN。
    target_basis: 'daily'（target_value=日額）或 'sum'（保額）。
    PER_PLAN 整組計劃不換算，原值回傳。
    """
    unit_map = {"PER_10000_SUM": 10000, "PER_100000_SUM": 100000,
                "PER_100_SUM": 100, "PER_100_DAILY": 100,
                "PER_1000_DAILY": 1000, "PER_1000_SUM": 1000}
    if unit_basis == "PER_PLAN":
        return annual_rate
    unit = unit_map[unit_basis]
    return annual_rate * target_value / unit


def payment_amount(annual: float, mode: str,
                   factors: Optional[dict] = None) -> float:
    f = {**DEFAULT_FACTORS, **(factors or {})}
    if mode == "annual":
        return annual
    return annual * f[mode]


# ---------- 查詢 ----------
def rates_for_product(product_id: str) -> List[dict]:
    usable = usable_doc_ids()
    return [r for r in load_rates()
            if r.get("product_id") == product_id
            and r.get("rate_doc_id") in usable]


def quote(product_id: str, age: int, gender: str,
          occupation_class: Optional[int] = None,
          payment_term_years: Optional[int] = None) -> dict:
    """回 {status: ok/no_table/over_age/under_age/need_occupation, rows:[...]}"""
    rows = rates_for_product(product_id)
    if not rows:
        return {"status": "no_table", "rows": []}
    if any(r.get("occupation_class") not in (None, "ALL") for r in rows) \
            and occupation_class is None:
        return {"status": "need_occupation", "rows": []}
    matched = []
    age_max_seen = None
    age_min_seen = None
    for r in rows:
        if r.get("gender") not in (gender, "ALL"):
            continue
        occ = r.get("occupation_class")
        if occ not in (None, "ALL") and str(occ) != str(occupation_class):
            continue
        if payment_term_years is not None and \
                r.get("payment_term_years") != payment_term_years:
            continue
        lo, hi = r.get("age_min"), r.get("age_max")
        if lo is not None:
            age_min_seen = lo if age_min_seen is None else min(age_min_seen, lo)
        if hi is not None:
            age_max_seen = hi if age_max_seen is None else max(age_max_seen, hi)
        if (lo is None or lo <= age) and (hi is None or age <= hi):
            matched.append(r)
    if matched:
        return {"status": "ok", "rows": matched}
    if age_max_seen is not None and age > age_max_seen:
        return {"status": "over_age", "rows": [], "age_max": age_max_seen}
    if age_min_seen is not None and age < age_min_seen:
        return {"status": "under_age", "rows": [], "age_min": age_min_seen}
    return {"status": "no_table", "rows": []}


# ---------- 打字試算解析 ----------
_CATEGORY_KEYWORDS = [
    ("accident", ("意外", "傷害")),
    ("cancer", ("癌症", "防癌", "重大傷病")),
    ("surgery", ("手術",)),
    ("ltc", ("長照", "長期照顧", "失能")),
    ("annuity", ("年金",)),
    ("medical", ("住院日額", "日額", "醫療", "實支")),
    ("life", ("壽險", "身故")),
]


def parse_quote_request(text: str) -> Optional[dict]:
    """解析「30歲 男 比較住院日額」類打字試算；非試算意圖回 None。"""
    t = re.sub(r"\s+", "", text or "")
    if not any(k in t for k in ("試算", "比較", "保費", "多少錢", "費率")):
        return None
    age_m = re.search(r"(\d{1,3})歲", t)
    birth_m = re.search(r"(19|20)\d{2}[-/年](\d{1,2})[-/月](\d{1,2})", t)
    if not age_m and not birth_m:
        # 有試算意圖但缺年齡 → 引導
        if "試算" in t or "保費" in t:
            return {"need": "age"}
        return None
    gender = "F" if any(k in t for k in ("女", "小姐", "太太")) else \
        "M" if any(k in t for k in ("男", "先生")) else None
    if gender is None:
        return {"need": "gender",
                "age": int(age_m.group(1)) if age_m else None}
    category = None
    for cat, kws in _CATEGORY_KEYWORDS:
        if any(k in t for k in kws):
            category = cat
            break
    occ_m = re.search(r"職業(?:類別)?([1-6])類?", t) or \
        re.search(r"第([1-6])類", t)
    result = {"gender": gender, "category": category or "medical",
              "occupation_class": int(occ_m.group(1)) if occ_m else None,
              "age_is_insurance_age": bool(age_m)}
    if age_m:
        result["age"] = int(age_m.group(1))
    else:
        y = int(re.search(r"((?:19|20)\d{2})", t).group(1))
        result["age"] = insurance_age(
            date(y, int(birth_m.group(2)), int(birth_m.group(3))),
            date.today())
        result["age_is_insurance_age"] = False
    return result


def _product_id(item: dict) -> str:
    return f"{item.get('insurer')}|{item.get('raw_name')}"


def compare_category(category: str, age: int, gender: str,
                     occupation_class: Optional[int] = None,
                     limit: int = 8) -> List[dict]:
    """同類已上架商品試算比較；有費率表者依換算年繳排序，
    無表者誠實列在後段標示，不悄悄漏掉（取前 limit 款有表 +
    最多 4 款無表代表）。"""
    items = product_catalog.approved_by_category(category)
    # 基準：日額類每1000日額；其餘每100萬保額；PER_PLAN 原值
    daily = category in ("medical", "surgery")
    target_basis = "daily" if daily else "sum"
    target_value = 1000 if daily else 1_000_000
    quoted, no_table, over = [], [], []
    for item in items:
        pid = _product_id(item)
        q = quote(pid, age, gender, occupation_class)
        entry = {"product": item, "product_id": pid, "status": q["status"]}
        if q["status"] == "ok":
            # 依單位決定基準：日額單位→每1,000日額；保額單位→每100萬。
            # 不可把一次金保額費率換算成日額（會誤比）。
            best = None
            for r in q["rows"]:
                is_daily_unit = "DAILY" in r["unit_basis"] or (
                    daily and r["unit_basis"] == "PER_100_SUM")
                basis = "daily" if is_daily_unit else "sum"
                value = 1000 if is_daily_unit else 1_000_000
                annual = convert_rate(r["annual_rate"], r["unit_basis"],
                                      basis, value)
                if best is None or annual < best[0]:
                    best = (annual, r, is_daily_unit)
            entry["annual"] = round(best[0])
            entry["monthly"] = round(payment_amount(best[0], "monthly"))
            entry["row"] = best[1]
            entry["basis_label"] = (
                "每1,000元日額" if best[2]
                else "每100萬元保額" if best[1]["unit_basis"] != "PER_PLAN"
                else f"計劃{best[1].get('plan_name', '')}整組")
            entry["sort_group"] = 0 if best[2] else 1
            quoted.append(entry)
        elif q["status"] == "over_age":
            entry["age_max"] = q.get("age_max")
            over.append(entry)
        elif q["status"] == "need_occupation":
            entry["status"] = "need_occupation"
            no_table.append(entry)
        else:
            no_table.append(entry)
    quoted.sort(key=lambda e: (e.get("sort_group", 0), e["annual"]))
    return quoted[:limit] + over[:2] + no_table[:4]


def build_quote_card(category: str, age: int, gender: str,
                     occupation_class: Optional[int] = None,
                     age_is_insurance_age: bool = True) -> FlexMessage:
    label = product_catalog.APPROVED_CATEGORIES.get(
        category, {}).get("label", category)
    entries = compare_category(category, age, gender, occupation_class)
    gender_label = "男性" if gender == "M" else "女性"
    age_note = f"保險年齡 {age} 歲" if age_is_insurance_age else f"{age} 歲"
    lines = []
    for e in entries:
        name = e["product"]["raw_name"].replace("國泰人壽", "國泰").replace(
            "富邦人壽", "富邦")
        if e["status"] == "ok":
            r = e["row"]
            term = r.get("payment_term_years")
            term_label = "一年期自然費率，會隨年齡調漲" if term == 1 else \
                f"繳費{term}年平準費率" if term else ""
            lines.append(
                f"• {name}\n  年繳約 {e['annual']:,} 元（{e['basis_label']}）"
                f"／月繳參考 {e['monthly']:,} 元"
                + (f"\n  {term_label}" if term_label else ""))
        elif e["status"] == "over_age":
            lines.append(f"• {name}\n  已超過承保年齡上限"
                         f"（最高 {e.get('age_max')} 歲）")
        elif e["status"] == "need_occupation":
            lines.append(f"• {name}\n  意外險需職業類別（第1~6類）才能試算，"
                         "請告訴我職業類別")
        else:
            lines.append(f"• {name}\n  暫無官方費率表")
    body = "\n".join(lines) if lines else "目前尚未收錄此類商品的官方費率表。"
    bubble = {
        "type": "bubble",
        "body": {"type": "box", "layout": "vertical", "spacing": "md",
                 "contents": [
                     {"type": "text", "text": f"💰 {label}保費試算比較",
                      "weight": "bold", "size": "lg", "wrap": True},
                     {"type": "text",
                      "text": f"條件：{age_note}・{gender_label}・表定年繳（未含折扣）",
                      "size": "sm", "color": "#666666", "wrap": True},
                     {"type": "text", "text": body, "size": "sm",
                      "wrap": True},
                     {"type": "text", "text": COMPLIANCE, "size": "xs",
                      "color": "#999999", "wrap": True},
                 ]},
    }
    return FlexMessage(
        alt_text=f"{label}保費試算比較（{age_note}・{gender_label}）",
        contents=FlexContainer.from_dict(bubble))


# ---------- 方案6：生效/取得日期與過期提醒 ----------
EXAMPLES_PATH = BASE_DIR / "data" / "premium_examples.json"
_examples_cache: Optional[dict] = None
STALE_NOTE = "費率可能已更新，請以官方為準。"


def doc_for_product(product_id: str) -> Optional[dict]:
    for d in load_rate_documents():
        if d.get("product_id") == product_id:
            return d
    return None


def rate_dates(product_id: str) -> dict:
    """effective_date 未知標 None（不編日期）；source_date 為取得日。"""
    d = doc_for_product(product_id) or {}
    return {"effective_date": d.get("effective_date"),
            "source_date": d.get("source_date")
            or (d.get("fetched_at") or "")[:10] or None}


def is_stale(source_date: Optional[str], today: Optional[date] = None) -> bool:
    """取得超過 12 個月視為可能過期。"""
    if not source_date:
        return False
    try:
        got = date.fromisoformat(str(source_date)[:10])
    except ValueError:
        return False
    today = today or date.today()
    months = (today.year - got.year) * 12 + (today.month - got.month)
    if today.day < got.day:
        months -= 1
    return months > 12


def stale_note(product_id: str, today: Optional[date] = None) -> str:
    dates = rate_dates(product_id)
    return STALE_NOTE if is_stale(dates["source_date"], today) else ""


# ---------- 方案2：投保範例照原樣顯示（不推算） ----------
def load_examples() -> dict:
    global _examples_cache
    if _examples_cache is None:
        try:
            data = json.loads(EXAMPLES_PATH.read_text(encoding="utf-8"))
            _examples_cache = data if isinstance(data, dict) else {}
        except Exception:
            _examples_cache = {}
    return _examples_cache


def example_for(product_id: str) -> Optional[dict]:
    return load_examples().get(product_id)


def example_text(product_id: str, age: Optional[int] = None,
                 gender: Optional[str] = None,
                 age_band: Optional[tuple] = None) -> Optional[str]:
    """條件一致才顯示範例金額；不一致只說明、不顯示金額；無範例回 None。"""
    ex = example_for(product_id)
    if not ex or not ex.get("examples"):
        return None
    date_note = f"（DM {ex['source_date']}）" if ex.get("source_date") else "（官方 DM）"
    for e in ex["examples"]:
        sex_ok = gender is None or e.get("sex") in (gender, "ALL", None)
        if age_band:
            age_ok = age_band[0] <= (e.get("age") or -1) <= age_band[1]
        elif age is not None:
            age_ok = e.get("age") == age
        else:
            age_ok = True
        if sex_ok and age_ok and e.get("annual"):
            sex_label = {"M": "男性", "F": "女性"}.get(e.get("sex"), "")
            term = f"，{e['premium_term']}" if e.get("premium_term") else ""
            cur = e.get("currency") or "元"
            basis = f"（{e['basis']}）" if e.get("basis") else ""
            return (f"官方投保範例：{e.get('age')} 歲{sex_label}{term}{basis}，"
                    f"年繳約 {e['annual']:,} {cur} {date_note}")
    first = ex["examples"][0]
    sex_label = {"M": "男性", "F": "女性"}.get(first.get("sex"), "")
    return (f"官方只提供 {first.get('age')} 歲{sex_label}的投保範例，"
            f"其他條件需試算{date_note}")
