from collections import Counter
from typing import Iterable, List
from urllib.parse import urlencode

from linebot.v3.messaging import (
    FlexContainer,
    FlexMessage,
    PostbackAction,
    QuickReply,
    QuickReplyItem,
)

from app.menu_registry import menu_by_action, postback_data

BUTTONS_PER_BUBBLE = 8
MAX_BUBBLES = 12  # LINE carousel 上限
LABEL_LIMIT = 40  # Flex 按鈕 label 上限
QUICK_REPLY_LABEL_LIMIT = 20  # LINE Quick Reply label 上限

# Quick Reply 快捷按鈕（V2.1）：postback canonical action，與 Rich Menu
# 同一 Action Router；displayText 用 registry canonical label。
# (顯示標籤含圖示, canonical action)
QUICK_REPLY_ITEMS = [
    ("📊 保單健診", "menu_checkup"),
    ("🧮 理賠試算", "menu_claim_calc"),
    ("⚖️ 商品比較", "menu_product_cmp"),
    ("👨‍💼 找顧問", "menu_advisor"),
]


def build_quick_reply() -> QuickReply:
    """主要回覆附的快捷按鈕列（顯示在輸入框上方，不擋打字）。"""
    items = []
    for label, action in QUICK_REPLY_ITEMS:
        menu = menu_by_action(action) or {}
        items.append(QuickReplyItem(action=PostbackAction(
            label=_truncate(label, QUICK_REPLY_LABEL_LIMIT),
            data=postback_data(action),
            display_text=menu.get("label") or label.split(" ", 1)[-1],
        )))
    return QuickReply(items=items)


def attach_quick_reply(messages: list) -> list:
    """把 Quick Reply 附到最後一則訊息（LINE 只顯示最後一則的 quickReply）。"""
    if messages:
        try:
            messages[-1].quick_reply = build_quick_reply()
        except Exception:
            pass  # 訊息型別不支援時略過，不擋回覆
    return messages


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _menu_button(label, data=None, text=None, primary=False, color=None):
    if data:
        action = {"type": "postback", "label": label, "data": data,
                  "displayText": label.split(" ", 1)[-1]}
    else:
        action = {"type": "message", "label": label, "text": text}
    btn = {"type": "button", "height": "sm", "action": action,
           "style": "primary" if primary else "secondary"}
    if color:
        btn["color"] = color
    return btn


def _menu_group(title, buttons):
    return ([{"type": "separator", "margin": "md"},
             {"type": "text", "text": title, "weight": "bold",
              "size": "sm", "color": "#1E3A5F"}] + buttons)


def build_insurance_main_menu() -> FlexMessage:
    """主選單分組：我的保障／規劃與商品／理賠／其他。

    V2.1 六格功能用 canonical act= 按鈕（與 Rich Menu 同一 Router）；
    保單規劃、保費體檢、家庭、同步、隱私、刪除等既有按鈕保留。
    """
    contents = []
    contents += _menu_group("📊 我的保障", [
        _menu_button("📊 保單健診", postback_data("menu_checkup"),
                     primary=True, color="#2F855A"),
        _menu_button("📁 我的保單", postback_data("menu_my_policies")),
        _menu_button("🧾 保費體檢", "action=premium_checkup"),
        _menu_button("👨‍👩‍👧 家庭保單", "action=family_menu"),
        _menu_button("📸 上傳保單照片", "action=guide_upload_policy"),
    ])
    contents += _menu_group("🧭 規劃與商品", [
        _menu_button("🧭 保單規劃", "action=start_planning", primary=True, color="#2B6CB0"),
        _menu_button("⚖️ 商品比較", postback_data("menu_product_cmp")),
        _menu_button("💡 為什麼需要保險", "action=edu_menu"),
        _menu_button("📄 條款查詢", postback_data("menu_clauses")),
    ])
    contents += _menu_group("🏥 理賠", [
        _menu_button("🧮 理賠試算", postback_data("menu_claim_calc"),
                     primary=True, color="#1F618D"),
        _menu_button("📖 理賠指南", postback_data("menu_claim_guide")),
    ])
    contents += _menu_group("⚙️ 其他", [
        _menu_button("🔄 同步保單", "action=sync_policies"),
        _menu_button("👨‍💼 找顧問", postback_data("menu_advisor")),
        _menu_button("🔒 隱私權", text="隱私權"),
        _menu_button("📜 免責聲明", text="免責聲明"),
        _menu_button("🗑️ 刪除我的資料", text="刪除我的資料"),
        _menu_button("🧹 清除記憶", "action=clear_memory"),
        _menu_button("🧑‍💼 顧問註冊", "action=register_agent"),
        _menu_button("🎫 我的推薦碼", "action=my_referral"),
        _menu_button("📄 條款版本", text="條款版本"),
    ])
    bubble_dict = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical",
                   "backgroundColor": "#1E3A5F", "paddingAll": "18px",
                   "contents": [
                       {"type": "text", "text": "🛡️ 智慧保險隨身助理",
                        "color": "#FFFFFF", "weight": "bold", "size": "lg"},
                       {"type": "text", "wrap": True, "size": "xs",
                        "color": "#D0E1F9", "margin": "sm",
                        "text": "點下面分組，或直接打字問問題／傳保單照片"}]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": contents},
        "footer": {"type": "box", "layout": "vertical", "paddingAll": "10px",
                   "contents": [{"type": "text", "wrap": True, "size": "xxs",
                                 "color": "#888888", "align": "center",
                                 "text": "💡 常用功能在輸入框上方 4 顆快捷按鈕"}]},
    }
    return FlexMessage(alt_text="智慧保險隨身助理功能選單",
                       contents=FlexContainer.from_dict(bubble_dict))


def _card_text(text, **kw):
    node = {"type": "text", "text": text, "wrap": True}
    node.update(kw)
    return node


def _pastel_header(action: str, title: str, subtitle: str) -> dict:
    menu = menu_by_action(action) or {}
    return {
        "type": "box", "layout": "vertical",
        "backgroundColor": menu.get("color") or "#F6ECD5",
        "paddingAll": "16px",
        "contents": [
            _card_text(title, color="#3D3428", weight="bold", size="lg"),
            _card_text(subtitle, color="#6B5D4F", size="xs", margin="sm"),
        ],
    }


def build_my_policies_card(rows: List[dict], display_name: str = "") -> FlexMessage:
    """我的保單卡：建檔筆數/投保公司/空狀態 + 健診、同步、上傳、主選單。

    rows 為 Sheets 格式建檔列（保險公司/險種名稱…），與健診同口徑；
    只呈現筆數與公司，不在此卡加總不同條件的保障金額。
    """
    rows = list(rows or [])
    body = []
    if display_name:
        body.append(_card_text(f"👤 {display_name} 的保單資料",
                               size="sm", weight="bold", color="#1E3A5F"))
    if rows:
        insurers = Counter(
            str(r.get("保險公司") or "").strip() or "未標示公司" for r in rows)
        body.append(_card_text(
            f"已建檔明細 {len(rows)} 筆，投保公司 {len(insurers)} 家：",
            size="sm", weight="bold", margin="sm"))
        for insurer, count in insurers.items():
            body.append(_card_text(f"• {insurer}：{count} 筆",
                                   size="sm", margin="xs"))
        plans = []
        for r in rows:
            plan = str(r.get("險種名稱") or "").strip()
            if plan and plan not in plans:
                plans.append(plan)
        if plans:
            shown = "、".join(plans[:6])
            if len(plans) > 6:
                shown += f" 等 {len(plans)} 種"
            body.append(_card_text(f"險種：{shown}", size="xs",
                                   color="#555555", margin="sm"))
        body.append(_card_text(
            "保障合計與缺口請看「保單健診」；資料有異動可同步或上傳照片更新。",
            size="xs", color="#888888", margin="sm"))
    else:
        body.append(_card_text(
            "目前查不到您的建檔保單。",
            size="sm", weight="bold", margin="sm"))
        body.append(_card_text(
            "可以上傳保單照片建檔，或請顧問協助同步保單資料；"
            "建檔後就能看保單健診與理賠試算。",
            size="sm", margin="sm"))
    footer = [
        _menu_button("📊 保單健診", postback_data("menu_checkup"),
                     primary=True, color="#2F855A"),
        _menu_button("🔄 同步保單", "action=sync_policies"),
        _menu_button("📸 上傳保單照片", "action=guide_upload_policy"),
        _menu_button("📋 主選單", text="主選單"),
    ]
    bubble = {
        "type": "bubble", "size": "mega",
        "header": _pastel_header("menu_my_policies", "📁 我的保單",
                                 "查詢明細・更新資料"),
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": footer},
    }
    return FlexMessage(alt_text="我的保單",
                       contents=FlexContainer.from_dict(bubble))


def build_claim_guide_card() -> FlexMessage:
    """理賠指南卡：情境、申請流程、應備文件清單（通用參考）。

    不放未核實的表單連結；文件要求以各保險公司/保單/事故類型為準。
    """
    sections = [
        ("🏥 常見情境",
         "住院、住院＋手術、門診手術/處置、意外受傷、癌症治療等，"
         "先確認您的保單有對應保障再申請。"),
        ("🧭 申請流程",
         "1. 確認保單與保障項目\n"
         "2. 就醫/出院時取得診斷證明與收據明細\n"
         "3. 填寫理賠申請書並檢附文件\n"
         "4. 送交保險公司（或請顧問協助送件）\n"
         "5. 等待審核，必要時依通知補件"),
        ("🗂️ 常見應備文件",
         "• 理賠申請書（各公司格式，向公司/顧問索取或官網下載）\n"
         "• 診斷證明書\n"
         "• 醫療費用收據與費用明細表\n"
         "• 身分證明文件影本\n"
         "• 存摺影本（理賠金匯款帳戶）\n"
         "• 手術另附手術/麻醉紀錄、意外另附事故證明（如公司要求）"),
        ("⚠️ 請注意",
         "各保險公司、保單與事故類型的要求不同，以上為常見參考清單，"
         "不是每件都必備、也不代表核賠保證；表單請以各公司正式管道為準。"
         "想先估金額或依您的保單列文件清單，可用「理賠試算」。"),
    ]
    body = []
    for title, text in sections:
        body.append(_card_text(title, size="sm", weight="bold",
                               color="#1E3A5F", margin="md"))
        body.append(_card_text(text, size="sm", margin="xs"))
    footer = [
        _menu_button("🧮 理賠試算", postback_data("menu_claim_calc"),
                     primary=True, color="#1F618D"),
        _menu_button("👨‍💼 找顧問", postback_data("menu_advisor")),
        _menu_button("📄 條款查詢", postback_data("menu_clauses")),
    ]
    bubble = {
        "type": "bubble", "size": "mega",
        "header": _pastel_header("menu_claim_guide", "📖 理賠指南",
                                 "申請流程・文件清單"),
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": footer},
    }
    return FlexMessage(alt_text="理賠指南：申請流程與文件清單",
                       contents=FlexContainer.from_dict(bubble))


def _policy_button(p: dict) -> dict:
    return {
        "type": "button",
        "style": "secondary",
        "height": "sm",
        "action": {
            "type": "postback",
            "label": _truncate(f"📄 {p['insurer']}｜{p['name']}", LABEL_LIMIT),
            "data": urlencode({"action": "select_policy", "policy_id": p["policy_id"]}),
            "displayText": _truncate(f"切換查詢：{p['insurer']} - {p['name']}", 300),
        },
    }


def _selector_bubble(buttons: List[dict], page: int, pages: int) -> dict:
    title = "📚 請選擇要查詢的保單商品"
    if pages > 1:
        title += f"（{page}/{pages}）"
    return {
        "type": "bubble",
        "size": "mega",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#2C5282",
            "paddingAll": "16px",
            "contents": [
                {"type": "text", "text": title, "color": "#FFFFFF", "weight": "bold", "size": "md", "wrap": True},
                {
                    "type": "text",
                    "text": "鎖定單一商品後再發問，可確保條款精準不混淆",
                    "color": "#E2E8F0",
                    "size": "xs",
                    "wrap": True,
                    "margin": "xs",
                },
            ],
        },
        "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": buttons},
    }


def build_policy_selector_menu(policies: Iterable[dict]) -> FlexMessage:
    buttons = [_policy_button(p) for p in policies]
    if not buttons:
        buttons = [{"type": "text", "text": "目前尚未設定任何保單商品。", "size": "sm", "wrap": True}]

    chunks = [buttons[i : i + BUTTONS_PER_BUBBLE] for i in range(0, len(buttons), BUTTONS_PER_BUBBLE)]
    chunks = chunks[:MAX_BUBBLES]
    bubbles = [_selector_bubble(chunk, i + 1, len(chunks)) for i, chunk in enumerate(chunks)]

    contents = bubbles[0] if len(bubbles) == 1 else {"type": "carousel", "contents": bubbles}
    return FlexMessage(alt_text="請選擇要查詢的保單商品", contents=FlexContainer.from_dict(contents))
