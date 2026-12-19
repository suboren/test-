from __future__ import annotations
import json
import random
from .models import Product, ProductType, is_publishable, validate_product, normalize_name


def load_products(path: str) -> tuple[list[Product], list[tuple[str, list[str]]]]:
    """讀取商品 JSON；回傳 (可上架商品, 被擋下的商品與原因)。"""
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    ok, rejected = [], []
    for d in raw:
        try:
            p = Product.from_dict(d)
        except Exception as e:  # 類型不在比較範圍（如壽險/手術定額）→ 待審清單，不 crash
            rejected.append((d.get("product_id", "?"),
                             [f"類型不在商品比較範圍：{d.get('type')}（{e}）"]))
            continue
        p.name = normalize_name(p.insurer, p.name)   # 匯入時去掉重複公司名（P2）
        errs = validate_product(p)
        if not p.on_sale:
            errs = errs + ["已停售"]
        if not p.reviewed_by:
            errs = errs + ["尚未人工審核"]
        (rejected.append((p.product_id, errs)) if errs else ok.append(p))
    return ok, rejected


def pick_for_scenario(products: list[Product], ptype: ProductType,
                      limit: int = 3, rng: random.Random | None = None) -> list[Product]:
    """規格 8.1：同類型、每家公司只取 1 款（最新條款版本），公司順序隨機輪替，最多 limit 款。"""
    rng = rng or random.Random()
    best: dict[str, Product] = {}
    for p in products:
        if p.type != ptype or not is_publishable(p):
            continue
        cur = best.get(p.insurer)
        if cur is None or p.clause_version > cur.clause_version:
            best[p.insurer] = p
    picks = list(best.values())
    rng.shuffle(picks)
    return picks[:limit]


def others_of_type(products: list[Product], ptype: ProductType, exclude_ids: set[str],
                   page: int = 0, page_size: int = 10) -> list[Product]:
    """「挑另一款來比」：同類型其他商品，依公司、名稱排序（不做推薦排序）。"""
    pool = sorted((p for p in products if p.type == ptype and is_publishable(p)
                   and p.product_id not in exclude_ids),
                  key=lambda p: (p.insurer, p.name))
    return pool[page * page_size:(page + 1) * page_size]
