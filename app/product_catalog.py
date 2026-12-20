"""查找保險商品：商品特色查詢 + 同類跨公司比較。

資料來源 data/products.json，內容依 data/pdfs/ 條款 PDF 整理並標註頁碼；
查不到的欄位在 JSON 內明寫「條款未載明/需洽保險公司」，不捏造數字。
本模組只做公開商品資訊呈現，不需隱私同意、不推薦特定商品購買。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlencode

from linebot.v3.messaging import FlexContainer, FlexMessage, TextMessage

from app import plain_reply, product_pipeline
from app.text_utils import strip_number_prefix

logger = logging.getLogger("insurance-line-bot")

BASE_DIR = Path(__file__).resolve().parent.parent
PRODUCTS_PATH = BASE_DIR / "data" / "products.json"

CATEGORIES: Dict[str, dict] = {
    "medical": {"label": "醫療", "icon": "🏥", "aliases": ("醫療險", "醫療", "住院醫療", "實支實付", "實支")},
    "surgery": {"label": "手術", "icon": "🩺", "aliases": ("手術險", "手術醫療", "手術", "門診手術")},
    "cancer": {"label": "癌症", "icon": "🎗️", "aliases": ("癌症險", "防癌險", "防癌", "癌症")},
    "usd_life": {"label": "美金儲蓄壽險", "icon": "💵",
                 "aliases": ("美金儲蓄", "美元儲蓄", "美金壽險", "美元壽險", "儲蓄壽險", "美金", "美元")},
}

INSURER_ALIASES = {"國泰": "國泰人壽", "富邦": "富邦人壽", "新光": "新光人壽"}

# 已上架商品（approved_products.json，國泰+富邦）瀏覽類別；每筆只歸一類，總數對得上。
APPROVED_CATEGORIES: Dict[str, dict] = {
    "medical": {"label": "醫療", "icon": "🏥"},
    "surgery": {"label": "手術", "icon": "🩺"},
    "cancer": {"label": "癌症", "icon": "🎗️"},
    "usd_life": {"label": "美金/外幣壽險", "icon": "💵"},
    "life": {"label": "壽險", "icon": "🛡️"},
    "annuity": {"label": "年金", "icon": "🌱"},
    "accident": {"label": "意外傷害", "icon": "⚡"},
    "ltc": {"label": "長照/失能", "icon": "🤝"},
}

DISCLAIMER = ("⚠️ 依條款整理，僅供看懂差異，不是叫你買哪一款；"
              "實際以保險公司條款與審核為準。")

_cache: Optional[List[dict]] = None


def load_products(path: Optional[Path] = None) -> List[dict]:
    global _cache
    if path is None and _cache is not None:
        return _cache
    try:
        data = json.loads((path or PRODUCTS_PATH).read_text(encoding="utf-8"))
    except Exception:
        logger.exception("讀取 products.json 失敗")
        data = []
    if path is None:
        _cache = data
    return data


def products_by_category(category: str) -> List[dict]:
    return [p for p in load_products() if p.get("category") == category]


def approved_category_of(item: dict) -> str:
    name = item.get("raw_name", "")
    tags = item.get("benefit_tags") or []
    statutory = item.get("statutory_type")
    if "癌" in name or "癌症險" in tags:
        return "cancer"
    if "手術" in name or "手術" in tags:
        return "surgery"
    if any(k in name for k in ("長期照顧", "失能", "長照")) or "長期照顧" in tags:
        return "ltc"
    if statutory == "ACCIDENT" or "意外" in name or "意外傷害" in tags:
        return "accident"
    if statutory == "HEALTH" or any(
            k in name for k in ("醫療", "住院", "重大傷病", "重大疾病", "特定疾病")):
        return "medical"
    if any(k in name for k in ("美元", "外幣", "美金")):
        return "usd_life"
    if statutory == "ANNUITY" or "年金" in name:
        return "annuity"
    return "life"


def approved_by_category(category: str) -> List[dict]:
    return [p for p in product_pipeline.load_approved_products()
            if approved_category_of(p) == category]


def get_product(product_id: str) -> Optional[dict]:
    for p in load_products():
        if p.get("product_id") == product_id:
            return p
    return None


def _detect_category(text: str) -> Optional[str]:
    # 長 alias 優先，避免「美金儲蓄」被「儲蓄」等短詞誤判；手術醫療歸手術
    hits = []
    for code, info in CATEGORIES.items():
        for alias in info["aliases"]:
            if alias in text:
                hits.append((len(alias), code))
    if not hits:
        return None
    hits.sort(reverse=True)
    return hits[0][1]


def _detect_insurer(text: str) -> Optional[str]:
    for alias, full in INSURER_ALIASES.items():
        if alias in text:
            return full
    return None


def parse_product_command(text: str) -> Optional[dict]:
    """解析商品查詢/比較文字指令；非本功能指令回 None（不攔截條款問答）。

    回傳 {"kind": "categories"|"list"|"detail"|"compare", ...}
    """
    t = strip_number_prefix(text)
    compact = t.replace(" ", "").replace("　", "")

    if compact in ("商品查詢", "查找保險商品", "查商品", "保險商品", "商品特色", "找商品"):
        return {"kind": "categories"}
    if compact in ("還有其他款商品", "其他款商品", "其他商品", "更多商品",
                   "全部商品", "還有哪些商品", "還有其他商品"):
        return {"kind": "more"}
    if compact in ("商品比較", "比較商品", "比較"):
        return {"kind": "categories", "mode": "compare"}

    if compact.startswith("比較"):
        category = _detect_category(compact[2:])
        if category:
            return {"kind": "compare", "category": category}
        return {"kind": "categories", "mode": "compare"}

    if compact.startswith(("查商品條款", "查商品", "商品查詢", "查找")):
        rest = compact
        for prefix in ("查商品條款", "商品查詢", "查商品", "查找"):
            if rest.startswith(prefix):
                rest = rest[len(prefix):]
                break
        insurer = _detect_insurer(rest)
        category = _detect_category(rest)
        # 商品名關鍵字直接命中
        for p in load_products():
            name = p["name"]
            for key in (name, name[:4]):
                if key and key in rest:
                    return {"kind": "detail", "product_id": p["product_id"]}
        if category:
            items = products_by_category(category)
            if insurer:
                items = [p for p in items if p["insurer"] == insurer]
            if len(items) == 1:
                return {"kind": "detail", "product_id": items[0]["product_id"]}
            return {"kind": "list", "category": category, "insurer": insurer}
        if rest:
            hits = product_pipeline.search_approved_products(rest)
            if hits:
                return {"kind": "approved", "keyword": rest, "items": hits}
        if insurer:
            return {"kind": "list", "category": None, "insurer": insurer}
        return {"kind": "categories"}
    return None


# ---------------------------------------------------------------- Flex 卡片
def _text(text: str, **kw) -> dict:
    node = {"type": "text", "text": text, "wrap": True}
    node.update(kw)
    return node


def _button(label: str, data: str, display: str, primary: bool = False) -> dict:
    return {
        "type": "button",
        "style": "primary" if primary else "secondary",
        "height": "sm",
        "adjustMode": "shrink-to-fit",
        "action": {"type": "postback", "label": label[:40], "data": data,
                   "displayText": display[:300]},
    }


def _bubble(title: str, subtitle: str, body: List[dict], footer: List[dict]) -> dict:
    return {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#1B4F72",
                   "paddingAll": "16px",
                   "contents": [_text(title, color="#FFFFFF", weight="bold", size="md"),
                                _text(subtitle, color="#D6EAF8", size="xs", margin="xs")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "14px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": footer},
    }


def build_category_card(mode: str = "browse") -> FlexMessage:
    body = []
    if mode == "compare":
        for code, info in CATEGORIES.items():
            items = products_by_category(code)
            insurers = "、".join(sorted({p["insurer"].replace("人壽", "") for p in items}))
            body.append(_button(
                f"{info['icon']} 比較{info['label']}（精選 {len(items)} 款：{insurers}）",
                urlencode({"action": "product_compare", "cat": code}),
                f"比較{info['label']}商品",
                primary=True,
            ))
        title = "⚖️ 商品比較"
        subtitle = "精選 7 款有完整條款整理，同類跨公司並排比較優劣"
    else:
        approved = product_pipeline.load_approved_products()
        for code, info in APPROVED_CATEGORIES.items():
            items = [p for p in approved if approved_category_of(p) == code]
            insurers = "、".join(sorted({p["insurer"].replace("人壽", "") for p in items}))
            body.append(_button(
                f"{info['icon']} 查看{info['label']}（{len(items)} 款：{insurers}）",
                urlencode({"action": "product_category", "cat": code}),
                f"查看{info['label']}商品",
            ))
        title = "🔍 查找保險商品"
        subtitle = (f"共 {len(approved)} 款可查（國泰+富邦），選類別瀏覽，"
                    "或打字「查商品 真吉富」「查商品 意萬平安」")
    footer = [_button("沒有看到想找的商品？", "action=product_more",
                      "還有其他款商品"),
              {"type": "button", "style": "secondary", "height": "sm",
               "adjustMode": "shrink-to-fit",
               "action": {"type": "message", "label": "💰 輸入年紀試算保費",
                          "text": "保費試算"}},
              _text(DISCLAIMER, size="xxs", color="#888888")]
    bubble = _bubble(title, subtitle, body, footer)
    return FlexMessage(alt_text=title, contents=FlexContainer.from_dict(bubble))


def build_product_list_card(category: Optional[str], insurer: Optional[str] = None) -> FlexMessage:
    approved = product_pipeline.load_approved_products()
    items = approved
    if category:
        items = [p for p in items if approved_category_of(p) == category]
    if insurer:
        items = [p for p in items if p["insurer"] == insurer]
    label = (APPROVED_CATEGORIES.get(category, {}).get("label")
             or CATEGORIES.get(category, {}).get("label") or insurer or "全部")
    body = []
    for p in items[:10]:
        idx = approved.index(p)
        tags = "、".join(p.get("benefit_tags") or [])
        body.append(_text(f"{p['insurer']}｜{p['raw_name']}", weight="bold", size="sm"))
        if tags:
            body.append(_text(f"保障重點：{tags}", size="xs", color="#555555"))
        body.append(_button(
            "看條款連結",
            urlencode({"action": "product_approved", "idx": idx}),
            f"查商品 {p['raw_name']}",
        ))
        body.append({"type": "separator", "margin": "md"})
    if not items:
        body = [_text("目前沒有符合的商品資料。", size="sm")]
    elif len(items) > 10:
        body.append(_text(
            f"先顯示前 10 款，共 {len(items)} 款。打字「查商品 關鍵字」可直接找，"
            "例如「查商品 真吉富」。", size="xs", color="#555555"))
    footer = []
    if category in CATEGORIES and len(products_by_category(category)) >= 2:
        footer.append(_button("⚖️ 精選同類比較",
                              urlencode({"action": "product_compare", "cat": category}),
                              f"比較{label}", primary=True))
    footer.append(_button("🔍 回商品類別", "action=product_categories", "商品查詢"))
    bubble = _bubble(f"🔍 {label}商品", f"共 {len(items)} 款，點選看條款連結", body, footer)
    return FlexMessage(alt_text=f"{label}商品清單", contents=FlexContainer.from_dict(bubble))


def build_product_detail_card(product: dict) -> FlexMessage:
    body = [_text("✨ 商品特色", weight="bold", size="sm", color="#1B4F72")]
    for f in product["features"][:3]:
        body.append(_text(f"• {plain_reply.plainify(str(f))}", size="sm"))
    body.append({"type": "separator", "margin": "md"})
    rows = [
        ("💰 賠什麼", product["benefits"]),
        ("⏳ 買了要等多久", product["waiting_period"]),
        ("🔁 明年還能續嗎", product["renewal"]),
        ("🧾 保費怎麼算", product["premium_type"]),
        ("👤 適合誰", product["suitable_for"]),
        ("⚠️ 要注意", product["cautions"]),
    ]
    for k, v in rows:
        body.append(_text(f"{k}：{plain_reply.plainify(str(v))}", size="sm"))
    footer = [
        _button("📄 問這款條款",
                urlencode({"action": "product_terms", "id": product["product_id"]}),
                f"查詢{product['insurer']}條款", primary=True),
        _button("⚖️ 同類比較",
                urlencode({"action": "product_compare", "cat": product["category"]}),
                f"比較{product['category_label']}"),
        _text(DISCLAIMER, size="xxs", color="#888888"),
    ]
    bubble = _bubble(f"{product['insurer']}｜{product['name']}",
                     f"{product['category_label']}・{product['form']}", body, footer)
    return FlexMessage(alt_text=f"{product['insurer']}{product['name']}特色",
                       contents=FlexContainer.from_dict(bubble))


_COMPARE_ROWS = [
    ("型態", "form"), ("💰 賠什麼", "benefits"),
    ("⏳ 要等多久", "waiting_period"),
    ("🔁 能續保嗎", "renewal"), ("🧾 保費", "premium_type"),
    ("✅ 優點", "strengths"), ("⚠️ 弱點", "weaknesses"),
    ("👤 適合誰", "suitable_for"),
]


def comparison_detail_text(category: str) -> str:
    """第三層：每款適合/優勢/弱點完整版（點詳細才展開）。"""
    return _comparison_full_text(category)


def comparison_summary_text(category: str) -> str:
    """第一層短結論：只講差別在哪，不重複比較卡表格。"""
    items = products_by_category(category)
    label = CATEGORIES[category]["label"]
    if len(items) < 2:
        return plain_reply.short_text(_comparison_full_text(category), max_lines=5)
    lines = [f"⚖️ {label}比較：先看結論",
             "👉 " + _compare_conclusion(category, items).split("。")[0] + "。",
             "👇 點「看詳細說明」看每款適合誰、弱點是什麼。"]
    return plain_reply.short_text("\n".join(lines))


def _comparison_full_text(category: str) -> str:
    items = products_by_category(category)
    label = CATEGORIES[category]["label"]
    if len(items) < 2:
        if items:
            p = items[0]
            return (f"⚖️ {label}目前只有 1 款：{p['insurer']}「{p['name']}」，無同類可比較。\n"
                    f"優勢：{p['strengths']}\n弱點：{p['weaknesses']}\n{DISCLAIMER}")
        return f"⚖️ {label}目前沒有商品資料。\n{DISCLAIMER}"
    lines = [f"⚖️ {label}優劣總結（明確判斷，不推薦購買）"]
    for p in items:
        lines.append(f"\n【{p['insurer']} {p['name']}】")
        lines.append(f"適合情境：{p['suitable_for']}")
        lines.append(f"優勢：{p['strengths']}")
        lines.append(f"弱點：{p['weaknesses']}")
    lines.append("\n結論：" + _compare_conclusion(category, items))
    lines.append(DISCLAIMER)
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def _compare_conclusion(category: str, items: List[dict]) -> str:
    by_insurer = {p["insurer"]: p for p in items}
    if category == "medical":
        return ("國泰新實全心意PLUS勝在保證續保＋實支/日額擇優＋外溢折減，但年總限額最高100萬、"
                "自然費率隨年齡漲；富邦鑫安實在勝在終身實支、累計上限200萬且無續保風險，"
                "但前5年限額受限、累計達200萬即終止。預算有限先補缺口選附約型，"
                "想一次鎖定終身保障選終身型——差別在保障期間與限額結構，不是誰全面勝出。")
    if category == "surgery":
        return ("新光Go實在勝在門診處置涵蓋廣（158項）＋保證續保，但只保門診、不保住院；"
                "國泰真康順勝在終身定額給付＋身故/祝壽，但非實支、無解約金。"
                "怕門診自費選實支附約，怕終身手術定額缺口選終身型，兩者保障範圍不同、可互補。")
    if category == "usd_life":
        return ("國泰美添增鑫繳費年期選擇較多（躉繳至10年）、祝壽105歲；"
                "富邦美利大運多了分期定期給付與55歲後月領式儲存生息，傳承安排較完整。"
                "兩者預定利率同為1.5%/2.25%、宣告利率皆非保證，勝負不在利率保證，"
                "在繳費彈性與給付方式；匯率風險兩者相同。")
    names = "、".join(p["insurer"] for p in items)
    return f"{names}各有適合情境與弱點（見上），依保障期間、限額與保費型態選擇，沒有全面勝出者。"


def build_comparison_card(category: str) -> FlexMessage:
    items = products_by_category(category)
    label = CATEGORIES[category]["label"]
    if len(items) < 2:
        return build_product_list_card(category)
    # 表格式：每列 = 欄位名 + 各商品值（baseline 水平排列）
    header = {"type": "box", "layout": "horizontal", "spacing": "sm", "contents":
              [_text("項目", size="xs", weight="bold", flex=2, color="#1B4F72")] +
              [_text(f"{p['insurer'].replace('人壽','')}\n{p['name'][:12]}",
                     size="xs", weight="bold", flex=5, color="#1B4F72") for p in items]}
    body = [header, {"type": "separator", "margin": "sm"}]
    for row_label, key in _COMPARE_ROWS:
        body.append({"type": "box", "layout": "horizontal", "spacing": "sm",
                     "margin": "sm", "contents":
                     [_text(row_label, size="xs", weight="bold", flex=2)] +
                     [_text(str(p.get(key, "條款未載明/需洽保險公司")), size="xs", flex=5)
                      for p in items]})
        body.append({"type": "separator", "margin": "sm"})
    footer = (plain_reply.detail_buttons("product_compare", has_reason=False)
              + [_button("🔍 回商品類別", "action=product_categories", "商品查詢"),
                 _text(DISCLAIMER, size="xxs", color="#888888")])
    bubble = _bubble(f"⚖️ {label}商品比較", f"{len(items)} 款同類並排比較", body, footer)
    return FlexMessage(alt_text=f"{label}商品比較", contents=FlexContainer.from_dict(bubble))


def approved_products_text(items) -> str:
    insurers = []
    for p in items[:5]:
        insurer = p.get("insurer")
        if insurer and insurer not in insurers:
            insurers.append(insurer)
    source = "、".join(insurers) + "公開資料" if insurers else "保險公司公開資料"
    lines = [f"🔍 查到這些商品（{source}）："]
    for p in items[:5]:
        tags = "、".join(p.get("benefit_tags") or [])
        lines.append(f"\n{p['raw_name']}")
        if tags:
            lines.append(f"保障重點：{tags}")
        if p.get("terms_url"):
            lines.append("條款：點卡片按鈕看官方條款")
    lines.append("\n⚠️ 僅供看懂商品，實際以保險公司條款為準。")
    return "\n".join(lines)


def _uri_button(label: str, uri: str) -> dict:
    return {
        "type": "button", "style": "primary", "height": "sm",
        "adjustMode": "shrink-to-fit",
        "action": {"type": "uri", "label": label[:40], "uri": uri},
    }


def build_approved_products_card(items) -> FlexMessage:
    """商品搜尋結果卡：條款走 uri 按鈕，不裸露超長編碼 URL。"""
    items = list(items or [])[:5]
    insurers = []
    for p in items:
        insurer = p.get("insurer")
        if insurer and insurer not in insurers:
            insurers.append(insurer)
    source = "、".join(insurers) + "公開資料" if insurers else "保險公司公開資料"
    body: List[dict] = []
    for p in items:
        body.append(_text(p.get("raw_name", ""), weight="bold", size="sm"))
        tags = "、".join(p.get("benefit_tags") or [])
        if tags:
            body.append(_text(f"保障重點：{tags}", size="xs", color="#555555"))
        uri = str(p.get("terms_url") or "")
        if uri.startswith(("https://", "http://")):
            body.append(_uri_button("📄 看官方條款", uri))
        body.append({"type": "separator", "margin": "md"})
    if not items:
        body = [_text("目前沒有符合的商品資料。", size="sm")]
    footer = [
        _button("🔍 回到商品選單", "action=product_categories", "商品查詢"),
        _text("⚠️ 僅供看懂商品，實際以保險公司條款為準。",
              size="xxs", color="#888888"),
    ]
    bubble = _bubble("🔍 查到這些商品", source, body, footer)
    return FlexMessage(alt_text="查到這些商品",
                       contents=FlexContainer.from_dict(bubble))


def catalog_counts() -> Dict[str, int]:
    approved = product_pipeline.load_approved_products()
    return {code: sum(1 for p in approved if approved_category_of(p) == code)
            for code in APPROVED_CATEGORIES}


def catalog_summary_text() -> str:
    counts = catalog_counts()
    parts = [f"{info['label']} {counts[code]} 款"
             for code, info in APPROVED_CATEGORIES.items()]
    return "、".join(parts) + f"，共 {sum(counts.values())} 款"


def build_product_more_card(category: Optional[str] = None,
                            unavailable: str = "",
                            guide_categories: Optional[List[str]] = None
                            ) -> FlexMessage:
    """PRODUCT_MORE / PRODUCT_UNAVAILABLE 回覆卡（真實 312 款款數）。"""
    counts = catalog_counts()
    total = sum(counts.values())
    body: List[dict] = []
    if unavailable:
        if unavailable == "新光人壽":
            body.append(_text(
                "商品查詢資料庫目前以國泰、富邦共 "
                f"{total} 款為主；新光只有 1 款精選手術條款可問，"
                "還沒有整批新光商品清單喔 🙏", size="sm"))
        else:
            body.append(_text(
                f"目前還沒有收錄「{unavailable}」的商品資料喔 🙏", size="sm"))
    guides = [c for c in (guide_categories or []) if c in APPROVED_CATEGORIES]
    if guides:
        for code in guides:
            info = APPROVED_CATEGORIES[code]
            note = "（重大傷病在醫療類裡）" if code == "medical" else ""
            body.append(_text(
                f"有喔！「{info['label']}」已收錄 {counts[code]} 款{note}，"
                "點下方按鈕就能看。", size="sm"))
    if category in APPROVED_CATEGORIES and not guides:
        info = APPROVED_CATEGORIES[category]
        body.append(_text(
            f"目前「{info['label']}」類別已收錄 {counts[category]} 款"
            "（國泰、富邦）；全部類別如下：", size="sm"))
    elif not unavailable and not guides:
        body.append(_text(
            f"目前資料庫已收錄 {total} 款商品（國泰、富邦），分 8 個類別：",
            size="sm"))
    for code, info in APPROVED_CATEGORIES.items():
        body.append(_text(f"{info['icon']} {info['label']}：{counts[code]} 款",
                          size="sm"))
    body.append(_text(
        "直接打字「查商品 關鍵字」也能找，例如「查商品 真吉富」。"
        "精選完整比較目前有 7 款（醫療/手術/癌症/美金儲蓄）。",
        size="xs", color="#555555"))
    footer: List[dict] = []
    for code in guides:
        footer.append(_button(
            f"查看{APPROVED_CATEGORIES[code]['label']}商品",
            urlencode({"action": "product_category", "cat": code}),
            f"查看{APPROVED_CATEGORIES[code]['label']}商品", primary=True))
    footer.append(_button("👨‍💼 找顧問幫我查", "action=contact_advisor",
                          "找顧問", primary=not guides))
    footer.append(_button("🔍 回到商品選單", "action=product_categories",
                          "商品查詢"))
    title = "🔍 還有哪些商品" if not unavailable else "🔍 商品收錄說明"
    bubble = _bubble(title, f"已收錄 {total} 款（國泰+富邦）", body, footer)
    return FlexMessage(alt_text=title, contents=FlexContainer.from_dict(bubble))


def messages_for_command(cmd: dict) -> List:
    kind = cmd.get("kind")
    if kind == "approved":
        return [build_approved_products_card(cmd.get("items") or [])]
    if kind == "categories":
        return [build_category_card(cmd.get("mode", "browse"))]
    if kind == "more":
        return [build_product_more_card(
            category=cmd.get("category"),
            guide_categories=cmd.get("guide_categories"))]
    if kind == "unavailable":
        return [build_product_more_card(unavailable=cmd.get("unavailable", ""))]
    if kind == "list":
        return [build_product_list_card(cmd.get("category"), cmd.get("insurer"))]
    if kind == "detail":
        product = get_product(cmd.get("product_id", ""))
        if product:
            return [build_product_detail_card(product)]
        return [TextMessage(text="找不到該商品資料，請輸入「商品查詢」重新選擇。")]
    if kind == "compare":
        category = cmd["category"]
        return [build_comparison_card(category),
                TextMessage(text=comparison_summary_text(category))]
    return [build_category_card()]
