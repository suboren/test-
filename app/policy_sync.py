"""Sheets「保單明細」→ DB policies 同步。

讓 R05 繳費/續保提醒有資料：依 user+保單號碼+險種去重更新，
推算 annual_premium（繳別換算）、next_billing_date（生效月日推算）、
expiry_date（生效+繳費年期）。外幣保單標記幣別存 coverage_summary_json，
annual_premium 以原幣別金額記錄（不做匯率換算，避免捏造匯率）。
"""
import logging
import re
from datetime import date
from typing import Dict, List, Optional, Tuple

from sqlalchemy import select

from app.db import Policy, User

logger = logging.getLogger(__name__)

CURRENCY_RULES = [
    ("美元", "USD"), ("美金", "USD"), ("USD", "USD"),
    ("澳幣", "AUD"), ("AUD", "AUD"),
    ("人民幣", "CNY"), ("CNY", "CNY"), ("RMB", "CNY"),
    ("日圓", "JPY"), ("日幣", "JPY"), ("JPY", "JPY"),
    ("歐元", "EUR"), ("EUR", "EUR"),
    ("港幣", "HKD"), ("HKD", "HKD"),
]
# 繳別 → (payment_freq, 每年期數, 間隔月數)；躉繳期數 0
FREQ_RULES = [
    ("躉", "lump_sum", 0, 0),
    ("半年", "semi_annual", 2, 6),
    ("季", "quarterly", 4, 3),
    ("月", "monthly", 12, 1),
    ("年", "annual", 1, 12),
]
CATEGORY_RULES = [
    ("cancer", ["防癌", "癌症", "重大傷病", "重大疾病", "特定傷病"]),
    ("accident", ["意外", "傷害", "骨折", "交通"]),
    ("travel", ["旅平", "旅行平安", "旅遊"]),
    ("disability_ltc", ["失能", "長照", "長期照顧", "看護"]),
    ("auto", ["汽車", "車險", "強制險"]),
    ("savings", ["還本", "增額", "利率變動", "年金", "儲蓄"]),
    ("medical", ["醫療", "住院", "日額", "實支", "手術", "健康"]),
    ("life", ["壽險", "終身壽", "定期壽"]),
]
PAID_UP_MARKERS = ("繳費期滿", "減額繳清", "繳清")


def parse_amount(raw) -> Tuple[Optional[float], str]:
    """解析「美元2,317元」「116,308元」「30萬元」→ (金額, 幣別)。"""
    text = str(raw or "").strip()
    if not text:
        return None, "TWD"
    currency = "TWD"
    for marker, code in CURRENCY_RULES:
        if marker in text:
            currency = code
            break
    m = re.search(r"([0-9][0-9,]*(?:\.[0-9]+)?)\s*(億|萬|千|仟)?", text)
    if not m:
        return None, currency
    value = float(m.group(1).replace(",", ""))
    value *= {"億": 100_000_000, "萬": 10_000, "千": 1_000, "仟": 1_000}.get(m.group(2), 1)
    return value, currency


def parse_freq(raw) -> Tuple[str, int, int]:
    text = str(raw or "")
    for marker, freq, periods, months in FREQ_RULES:
        if marker in text:
            return freq, periods, months
    return "annual", 1, 12


def parse_date(raw) -> Optional[date]:
    """支援 2026-12-15、2026/12/15、民國 115/12/15、115年12月15日。"""
    text = str(raw or "").strip()
    m = re.search(r"(\d{2,4})[-/年](\d{1,2})[-/月](\d{1,2})", text)
    if not m:
        return None
    year, month, day = (int(x) for x in m.groups())
    if year < 200:  # 民國年
        year += 1911
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _add_months(d: date, months: int) -> date:
    total = (d.year * 12 + d.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    # 月底溢出（1/31 + 1 月）夾到該月最後一天
    if month == 12:
        next_first = date(year + 1, 1, 1)
    else:
        next_first = date(year, month + 1, 1)
    from datetime import timedelta
    last_day = (next_first - timedelta(days=1)).day
    return date(year, month, min(d.day, last_day))


def next_billing_date(effective: Optional[date], freq_months: int,
                      today: Optional[date] = None,
                      expiry: Optional[date] = None) -> Optional[date]:
    """由生效日期依繳別間隔推算下一個（含今天）繳費日；躉繳/已到期回 None。"""
    if not effective or freq_months <= 0:
        return None
    today = today or date.today()
    candidate = effective
    while candidate < today:
        candidate = _add_months(candidate, freq_months)
    if expiry and candidate > expiry:
        return None
    return candidate


def expiry_date(effective: Optional[date], payment_term_raw) -> Optional[date]:
    if not effective:
        return None
    text = str(payment_term_raw or "")
    if "終身" in text:
        return None
    m = re.search(r"(\d+)\s*年", text)
    if not m:
        return None
    return _add_months(effective, int(m.group(1)) * 12)


def classify_category(product_name: str) -> str:
    for category, keywords in CATEGORY_RULES:
        if any(kw in product_name for kw in keywords):
            return category
    return "medical"


def _cell(row: dict, key: str) -> str:
    return str(row.get(key, "") or "").strip()


def sync_policy_rows(database, rows: List[dict],
                     today: Optional[date] = None) -> Dict[str, int]:
    """把 Sheets 列同步進 DB。回傳 {created, updated, skipped}。DB 未啟用回全 0。"""
    result = {"created": 0, "updated": 0, "skipped": 0}
    if not database.enabled:
        return result
    today = today or date.today()

    # 同一保單多列時，總保費只在單列保單才可當單項用，避免重複計算
    group_counts: Dict[Tuple[str, str], int] = {}
    for row in rows:
        key = (_cell(row, "LINE User ID"), _cell(row, "保單號碼"))
        group_counts[key] = group_counts.get(key, 0) + 1

    with database.Session() as s:
        users: Dict[str, User] = {}
        for row in rows:
            line_user_id = _cell(row, "LINE User ID")
            product_name = _cell(row, "險種名稱")
            insurer = _cell(row, "保險公司")
            if not line_user_id or not product_name or not insurer:
                result["skipped"] += 1
                continue
            user = users.get(line_user_id)
            if user is None:
                user = s.scalar(select(User).where(User.line_user_id == line_user_id))
                if not user:
                    user = User(line_user_id=line_user_id, binding_status="policy_linked",
                                lifecycle_stage="policyholder")
                    s.add(user)
                    s.flush()
                users[line_user_id] = user
            # Sheets 尾端欄位：好友顯示名稱同步進 DB，方便辨識資料歸屬
            sheet_name = _cell(row, "LINE 顯示名稱")
            if sheet_name and user.display_name != sheet_name:
                user.display_name = sheet_name[:100]

            policy_number = _cell(row, "保單號碼") or None
            effective = parse_date(_cell(row, "生效日期"))
            freq, periods, freq_months = parse_freq(_cell(row, "繳別"))
            item_amount, item_currency = parse_amount(_cell(row, "單項保費"))
            total_amount, total_currency = parse_amount(_cell(row, "總保費"))
            if item_amount is not None:
                premium, currency = item_amount, item_currency
            elif total_amount is not None and group_counts.get((line_user_id, policy_number or ""), 0) <= 1:
                premium, currency = total_amount, total_currency
            else:
                premium, currency = None, total_currency
            annual_premium = premium * periods if premium is not None else 0.0

            note = _cell(row, "辨識備註")
            expiry = expiry_date(effective, _cell(row, "繳費年期"))
            paid_up = any(marker in note for marker in PAID_UP_MARKERS)
            billing = None if paid_up else next_billing_date(effective, freq_months, today, expiry)
            status = "active"
            if expiry and expiry < today:
                status = "expired"
                billing = None

            existing = s.scalar(select(Policy).where(
                Policy.owner_user_id == user.id,
                Policy.policy_number_masked == policy_number,
                Policy.product_name == product_name))
            values = dict(
                source_type="ocr_checkup",
                insurer_name=insurer,
                policy_number_masked=policy_number,
                product_category=classify_category(product_name),
                product_name=product_name,
                policy_status=status,
                annual_premium=annual_premium,
                payment_freq=freq,
                next_billing_date=billing,
                expiry_date=expiry,
                coverage_summary_json={
                    "currency": currency,
                    "sum_insured": _cell(row, "保額/計畫別"),
                    "plan_type": _cell(row, "主/附約"),
                    "payment_term": _cell(row, "繳費年期"),
                    "effective_date": effective.isoformat() if effective else "",
                    "note": note,
                    "paid_up": paid_up,
                    "source": "sheets_sync",
                },
            )
            if existing:
                # 保留家庭歸戶的要保人標記，避免同步洗掉豁免檢查資料
                old_applicant = (existing.coverage_summary_json or {}).get(
                    "applicant_label")
                if old_applicant:
                    values["coverage_summary_json"]["applicant_label"] = old_applicant
                for k, v in values.items():
                    setattr(existing, k, v)
                result["updated"] += 1
            else:
                s.add(Policy(owner_user_id=user.id, **values))
                result["created"] += 1
            if user.binding_status == "unbound":
                user.binding_status = "policy_linked"
        s.commit()
    logger.info("Sheets 保單同步完成：%s", result)
    return result


# payment_freq（DB）→ 繳別文字（Sheets 格式），供 DB 優先讀取時還原列格式
_FREQ_LABELS = {
    "annual": ("年繳", 1), "semi_annual": ("半年繳", 2),
    "quarterly": ("季繳", 4), "monthly": ("月繳", 12), "lump_sum": ("躉繳", 0),
}
_CURRENCY_LABELS = {"USD": "美元", "AUD": "澳幣", "CNY": "人民幣",
                    "JPY": "日圓", "EUR": "歐元", "HKD": "港幣"}


def rows_from_db_policies(policies: List[dict], line_user_id: str) -> List[dict]:
    """把 DB policies（Database.user_policies 格式）還原成 Sheets 列格式，
    讓健診彙總沿用 summarize_user_policies 同一口徑（DB 優先、Sheets 備援）。

    annual_premium 已是年化金額，還原單項保費 = 年化 / 每年期數；
    總保費留空避免與單項重複計算（與 sync 時的取捨一致）。
    """
    rows = []
    for p in policies:
        cov = p.get("coverage_summary_json") or {}
        freq_label, periods = _FREQ_LABELS.get(p.get("payment_freq") or "annual",
                                               ("年繳", 1))
        annual = p.get("annual_premium") or 0
        if periods > 0 and annual:
            item = annual / periods
            item_text = f"{item:,.0f}" if float(item).is_integer() else f"{item:,.2f}"
            currency = _CURRENCY_LABELS.get(cov.get("currency") or "TWD", "")
            if currency:
                item_text = f"{currency}{item_text}元"
        else:
            item_text = ""
        rows.append({
            "LINE User ID": line_user_id,
            "保險公司": p.get("insurer_name") or "",
            "保單號碼": p.get("policy_number_masked") or "",
            "生效日期": cov.get("effective_date") or "",
            "繳別": freq_label,
            "總保費": "",
            "險種名稱": p.get("product_name") or "",
            "主/附約": cov.get("plan_type") or "",
            "保額/計畫別": cov.get("sum_insured") or "",
            "繳費年期": cov.get("payment_term") or "",
            "單項保費": item_text,
            "辨識備註": cov.get("note") or "",
        })
    return rows
