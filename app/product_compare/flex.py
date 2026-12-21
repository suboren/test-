"""LINE 訊息產生器。全部回傳 dict（LINE Messaging API 的 JSON 格式），
在 line-bot-sdk v3 中可用：
    from linebot.v3.messaging import FlexMessage, FlexContainer, TextMessage, QuickReply
    FlexMessage(alt_text=alt, contents=FlexContainer.from_dict(bubble_or_carousel))
"""
from __future__ import annotations
from .models import Product, ProductType, TYPE_LABEL, PAYOUT_TEXT

DISCLAIMER = ("本服務僅提供商品資訊整理與比較，不構成投保建議。各商品保障內容、除外責任與理賠條件，"
              "以保險公司核准之保單條款為準。投保前請詳閱條款，或洽合格之保險業務員。")
ORDER_NOTE = "以下依隨機順序列出不同公司的同類商品，非推薦排序。"

SCENARIO_CHOICES = [
    ("住院手術怕自費太貴", "action=compare_scenario&sc=reimbursement"),
    ("住院請假怕沒收入", "action=compare_scenario&sc=daily_hospital"),
    ("怕得大病要一大筆錢", "action=compare_scenario&sc=critical"),
    ("不確定，幫我分辨", "action=compare_scenario&sc=unsure"),
    ("其他類型", "action=compare_scenario&sc=other"),
]


def _cut(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[: n - 1] + "…"


def _pb(label: str, data: str) -> dict:
    return {"type": "postback", "label": _cut(label, 20), "data": data, "displayText": label}


def scenario_quick_reply(text: str = "你最擔心哪一種情況？") -> dict:
    """第一層：需求情境（P3）。"""
    return {"type": "text", "text": text,
            "quickReply": {"items": [{"type": "action", "action": _pb(l, d)} for l, d in SCENARIO_CHOICES]}}


def critical_explain_bubble() -> dict:
    """重大傷病 vs 重大疾病說明卡（D6）。"""
    return {"type": "bubble", "body": {"type": "box", "layout": "vertical", "spacing": "md", "contents": [
        {"type": "text", "text": "兩種「大病險」差在哪？", "weight": "bold", "size": "lg"},
        {"type": "text", "wrap": True, "size": "sm",
         "text": "重大傷病：以取得健保「重大傷病證明」為主要理賠依據，範圍較廣。"},
        {"type": "text", "wrap": True, "size": "sm",
         "text": "重大疾病：以保單條款列出的特定疾病與定義為理賠依據。"}]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
            {"type": "button", "style": "primary", "action": _pb("看重大傷病", "action=compare_scenario&sc=critical_illness_nhi")},
            {"type": "button", "style": "primary", "action": _pb("看重大疾病", "action=compare_scenario&sc=critical_illness_listed")},
            {"type": "button", "action": _pb("上一步", "action=compare_nav&to=back")},
            {"type": "button", "action": _pb("重新選擇", "action=compare_nav&to=menu")}]}}


def _row(label: str, value: str, limit: int) -> dict:
    return {"type": "box", "layout": "vertical", "contents": [
        {"type": "text", "text": label, "size": "xs", "color": "#888888"},
        {"type": "text", "text": _cut(value, limit), "size": "sm", "wrap": True}]}


def comparison_bubble(p: Product, premium_text: str = "需試算") -> dict:
    """比較卡：固定 5 欄、固定順序（P2、規格 5.1）。公司名只出現一次。"""
    renew = f"；{p.renewal}" if p.renewal else ""
    limit = p.key_limits[0] if p.key_limits else "—"
    limit_ref = p.clause_refs.get("key_limits", "")
    return {"type": "bubble", "size": "kilo",
            "header": {"type": "box", "layout": "vertical", "contents": [
                {"type": "text", "text": _cut(p.name, 40), "weight": "bold", "wrap": True},
                {"type": "text", "text": f"{p.insurer} · {TYPE_LABEL[p.type]}", "size": "xs", "color": "#888888"}]},
            "body": {"type": "box", "layout": "vertical", "spacing": "md", "contents": [
                _row("解決什麼痛點", p.pain_point or "—", 20),
                _row("怎麼理賠", PAYOUT_TEXT[p.payout_mode], 25),
                _row("繳費與續保", f"{p.term}／{p.premium_term}{renew}", 25),
                _row("參考保費", premium_text, 20),
                _row("最容易踩雷的限制", f"{limit}（{limit_ref}）" if limit_ref else limit, 25),
                {"type": "text", "size": "xxs", "color": "#aaaaaa", "wrap": True,
                 "text": f"資料更新：{p.data_updated_at.isoformat()} · 條款版本 {p.clause_version}"}]},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
                {"type": "button", "style": "primary", "action": _pb("看白話理賠範例", f"action=compare_claim&id={p.product_id}")},
                {"type": "button", "style": "secondary", "action": _pb("挑另一款來比", f"action=compare_swap&id={p.product_id}")},
                {"type": "button", "style": "link", "height": "sm",
                 "action": _pb("看我的參考保費", f"action=compare_premium&id={p.product_id}")},
                *([{"type": "button", "style": "link", "height": "sm",
                    "action": {"type": "uri", "label": "到官網試算",
                               "uri": p.official_quote_url}}]
                  if getattr(p, "official_quote_url", "") else []),
                {"type": "button", "style": "link", "height": "sm",
                 "action": _pb("我有業務員報的保費",
                               f"action=compare_user_premium&id={p.product_id}")}]}}


def action_bubble(liff_url: str | None) -> dict:
    btns = [{"type": "button", "action": _pb("換一個情境", "action=compare_nav&to=menu")},
            {"type": "button", "action": _pb("其他類型（312款瀏覽）", "action=compare_nav&to=other")},
            {"type": "button", "action": _pb("上一步", "action=compare_nav&to=back")},
            {"type": "button", "action": _pb("重新選擇", "action=compare_nav&to=menu")}]
    if liff_url:
        btns.insert(0, {"type": "button", "style": "primary",
                        "action": {"type": "uri", "label": "進入完整比較", "uri": liff_url}})
    # 按鈕放 body 緊接文字：carousel 等高時不用 footer 釘底，避免中間空白。
    return {"type": "bubble", "size": "kilo", "body": {"type": "box", "layout": "vertical", "spacing": "md",
            "contents": [{"type": "text", "text": "想看更完整的比較？", "weight": "bold"},
                         {"type": "text", "text": DISCLAIMER, "size": "xxs", "wrap": True, "color": "#888888"},
                         {"type": "separator", "margin": "md"}] + btns}}


def comparison_message(products: list[Product], premiums: dict[str, str] | None = None,
                       liff_url: str | None = None) -> dict:
    """比較輪播：最多 3 款＋1 張操作卡；同一輪播必須同類型（D5）。"""
    premiums = premiums or {}
    if not products:
        return {"type": "text", "text": "目前尚未收錄此類商品。",
                "quickReply": {"items": [{"type": "action", "action": _pb("換一個情境", "action=compare_nav&to=menu")}]}}
    types = {p.type for p in products}
    if len(types) != 1:
        raise ValueError("同一個比較輪播只能放同一種類型的商品")
    products = products[:3]
    bubbles = [comparison_bubble(p, premiums.get(p.product_id, "需試算")) for p in products]
    bubbles.append(action_bubble(liff_url))
    note = ORDER_NOTE if len(products) > 1 else "目前只收錄 1 款，無法並排比較。"
    return {"type": "flex", "altText": f"{TYPE_LABEL[products[0].type]}比較（{len(products)} 款）· {note}",
            "contents": {"type": "carousel", "contents": bubbles}}


def claim_example_bubble(product: Product, text: str) -> dict:
    """白話理賠範例卡；條款 PDF 只放在最底部小字（P1）。"""
    return {"type": "bubble", "body": {"type": "box", "layout": "vertical", "spacing": "md", "contents": [
        {"type": "text", "text": _cut(product.name, 40), "weight": "bold", "wrap": True},
        {"type": "text", "text": text, "size": "sm", "wrap": True}]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
            {"type": "button", "style": "primary", "action": _pb("回到比較", "action=compare_nav&to=compare")},
            {"type": "button", "action": _pb("上一步", "action=compare_nav&to=back")},
            {"type": "button", "action": _pb("重新選擇", "action=compare_nav&to=menu")},
            {"type": "button", "style": "link", "height": "sm",
             "action": {"type": "uri", "label": "原始條款參考（PDF）", "uri": product.clause_url}}]}}


def error_message() -> dict:
    return scenario_quick_reply("系統忙碌中，請稍後再試。也可以先從下面重新選一個情境：")
