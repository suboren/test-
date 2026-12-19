from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date
from enum import Enum


class ProductType(str, Enum):
    REIMBURSEMENT = "reimbursement"                    # 實支實付
    DAILY_HOSPITAL = "daily_hospital"                  # 住院日額
    CRITICAL_ILLNESS_NHI = "critical_illness_nhi"      # 重大傷病（以健保重大傷病證明為主要依據）
    CRITICAL_ILLNESS_LISTED = "critical_illness_listed"  # 重大疾病（以條款列舉疾病為依據）


class PayoutMode(str, Enum):
    ACTUAL_EXPENSE_CAPPED = "actual_expense_capped"    # 收據內花多少賠多少（有上限）
    FIXED_PER_DAY = "fixed_per_day"                    # 按住院天數定額
    LUMP_SUM = "lump_sum"                              # 一次給付


TYPE_LABEL = {
    ProductType.REIMBURSEMENT: "實支實付",
    ProductType.DAILY_HOSPITAL: "住院日額",
    ProductType.CRITICAL_ILLNESS_NHI: "重大傷病",
    ProductType.CRITICAL_ILLNESS_LISTED: "重大疾病",
}

PAYOUT_TEXT = {
    PayoutMode.ACTUAL_EXPENSE_CAPPED: "收據內花多少賠多少，各項有上限",
    PayoutMode.FIXED_PER_DAY: "按住院天數，每天固定給付",
    PayoutMode.LUMP_SUM: "符合條件時一次給付",
}

# 規格 4.2：類型 × 理賠方式 × 必填參數
RULES = {
    ProductType.REIMBURSEMENT: (PayoutMode.ACTUAL_EXPENSE_CAPPED,
                                ("misc_cap_per_stay", "surgery_cap_per_op")),
    ProductType.DAILY_HOSPITAL: (PayoutMode.FIXED_PER_DAY,
                                 ("daily_amount", "max_days")),
    ProductType.CRITICAL_ILLNESS_NHI: (PayoutMode.LUMP_SUM, ("lump_sum_amount",)),
    ProductType.CRITICAL_ILLNESS_LISTED: (PayoutMode.LUMP_SUM,
                                          ("lump_sum_amount", "disease_list")),
}


@dataclass
class Product:
    product_id: str
    insurer: str
    name: str
    type: ProductType
    payout_mode: PayoutMode
    term: str
    premium_term: str
    params: dict                    # 試算用參數，例如 daily_amount、max_days
    key_limits: list[str]           # 最容易踩雷的限制（最多 3 條）
    clause_refs: dict[str, str]     # 欄位 → 條號，例如 {"payout_mode": "第 12 條"}
    clause_url: str
    clause_version: str
    data_updated_at: date
    on_sale: bool = True
    reviewed_by: str | None = None
    renewal: str | None = None      # 一年期商品必填：保證續保／非保證續保
    pain_point: str = ""            # 「解決什麼痛點」一句話
    rate_product_id: str = ""       # premium_rates 費率表 product_id（insurer|raw_name）
    official_quote_url: str = ""    # 官方商品/試算頁（已知才填，沒有不顯示按鈕）
    note: str = ""                  # 資料來源/參數基準註記

    @staticmethod
    def from_dict(d: dict) -> "Product":
        d = dict(d)
        d["type"] = ProductType(d["type"])
        d["payout_mode"] = PayoutMode(d["payout_mode"])
        if isinstance(d.get("data_updated_at"), str):
            d["data_updated_at"] = date.fromisoformat(d["data_updated_at"])
        return Product(**d)


def normalize_name(insurer: str, name: str) -> str:
    """去掉商品名稱前面重複的公司名，例如「國泰人壽｜國泰人壽 XXX」→「XXX」（P2）。"""
    n = name.strip()
    changed = True
    while changed:
        changed = False
        for sep in ("｜", "|", " ", "　", "-", "－"):
            prefix = insurer + sep
            if n.startswith(prefix):
                n = n[len(prefix):].strip(); changed = True
        if n.startswith(insurer) and len(n) > len(insurer):
            n = n[len(insurer):].lstrip("｜| 　-－"); changed = True
    return n


def validate_product(p: Product) -> list[str]:
    """回傳錯誤清單；空清單才可上架（P4、D2、D8）。"""
    errors: list[str] = []
    mode, required = RULES[p.type]
    if p.payout_mode != mode:
        errors.append(f"類型 {TYPE_LABEL[p.type]} 的理賠方式必須是 {mode.value}，目前是 {p.payout_mode.value}")
    for k in required:
        if p.params.get(k) in (None, "", [], 0):
            errors.append(f"缺少必填參數 {k}")
    if p.insurer and p.insurer in p.name:
        errors.append("商品名稱不可包含保險公司名稱（請先用 normalize_name 處理）")
    if not p.clause_url or not p.clause_version:
        errors.append("缺少條款連結或條款版本")
    if "payout_mode" not in p.clause_refs:
        errors.append("理賠方式必須標註條款條號")
    if len(p.key_limits) > 3:
        errors.append("key_limits 最多 3 條")
    if "一年" in p.term and not p.renewal:
        errors.append("一年期商品必須標明是否保證續保")
    return errors


def is_publishable(p: Product) -> bool:
    return p.on_sale and bool(p.reviewed_by) and not validate_product(p)
