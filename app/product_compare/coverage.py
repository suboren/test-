"""方案0：只算醫療比較真正需要的費率覆蓋率。

兩層分開呈現：
1. compare_products 可上架商品（4 種醫療類型，實際會出現在比較卡）。
2. 312 款已上架中醫療相關候選（依 benefit_tags/名稱歸入 4 類型，
   mock 標註待條款確認，僅供決定優先補哪幾款）。
有費率 = rate_documents 中 FULL_TABLE + parsed/approved。
"""
from __future__ import annotations

from .models import Product, ProductType, TYPE_LABEL

# 312 候選歸類：優先序 重大傷病 > 重大疾病 > 實支實付 > 住院日額
_RULES = [
    (ProductType.CRITICAL_ILLNESS_NHI, ("重大傷病",)),
    (ProductType.CRITICAL_ILLNESS_LISTED, ("重大疾病", "特定疾病", "特定傷病")),
    (ProductType.REIMBURSEMENT, ("實支實付",)),
    (ProductType.DAILY_HOSPITAL, ("住院日額", "日額")),
]


def medical_type_of_approved(item: dict) -> ProductType | None:
    """312 款已上架商品歸入 4 種醫療類型；非醫療回 None。"""
    text = item.get("raw_name", "") + " ".join(item.get("benefit_tags") or [])
    if item.get("payment_mode") == "實支實付":
        text += "實支實付"
    for ptype, kws in _RULES:
        if any(k in text for k in kws):
            return ptype
    return None


def coverage_report(products: list[Product], rate_product_ids: set) -> list[dict]:
    """規格方案0：每類型候選/有費率/公司數/有費率公司數+缺費率清單。

    products 為 compare 可上架商品；rate_product_ids 為有可用費率表的
    rate product_id 集合（比對 p.rate_product_id 或 p.product_id）。
    """
    rows = []
    for t in ProductType:
        cands = [p for p in products if p.type == t]
        with_rate = [p for p in cands
                     if (p.rate_product_id or p.product_id) in rate_product_ids]
        rows.append({
            "type": t.value, "label": TYPE_LABEL[t],
            "products": len(cands), "with_rate": len(with_rate),
            "insurers": len({p.insurer for p in cands}),
            "insurers_with_rate": len({p.insurer for p in with_rate}),
            "missing": [f"{p.insurer} {p.name}" for p in cands
                        if p not in with_rate],
        })
    return rows


def approved_medical_coverage(approved: list[dict],
                              rate_docs: list[dict]) -> list[dict]:
    """312 款中醫療候選的費率狀態（parsed/needs_review/sample/none）。"""
    doc_by_pid = {d["product_id"]: d for d in rate_docs}
    rows = []
    for t in ProductType:
        cands = [p for p in approved if medical_type_of_approved(p) == t]
        status = {"parsed": [], "needs_review": [], "sample": [], "none": []}
        for p in cands:
            pid = f"{p['insurer']}|{p['raw_name']}"
            d = doc_by_pid.get(pid)
            if d and d.get("doc_type") == "FULL_TABLE" and \
                    d.get("parse_status") in ("parsed", "approved"):
                status["parsed"].append(p)
            elif d and d.get("doc_type") == "FULL_TABLE":
                status["needs_review"].append(p)
            elif d and d.get("doc_type") == "SAMPLE_ONLY":
                status["sample"].append(p)
            else:
                status["none"].append(p)
        rows.append({
            "type": t.value, "label": TYPE_LABEL[t],
            "products": len(cands),
            "with_rate": len(status["parsed"]),
            "needs_review": len(status["needs_review"]),
            "sample_only": len(status["sample"]),
            "none": len(status["none"]),
            "insurers": len({p["insurer"] for p in cands}),
            "insurers_with_rate": len({p["insurer"] for p in status["parsed"]}),
            "missing": [f"{p['insurer']} {p['raw_name']}"
                        for k in ("needs_review", "sample", "none")
                        for p in status[k]],
        })
    return rows
