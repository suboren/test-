from typing import Iterable, List
from urllib.parse import urlencode

from linebot.v3.messaging import (
    FlexContainer,
    FlexMessage,
    MessageAction,
    QuickReply,
    QuickReplyItem,
)

BUTTONS_PER_BUBBLE = 8
MAX_BUBBLES = 12  # LINE carousel 上限
LABEL_LIMIT = 40  # Flex 按鈕 label 上限
QUICK_REPLY_LABEL_LIMIT = 20  # LINE Quick Reply label 上限

# Quick Reply 快捷按鈕：點選等同送出對應文字指令，使用者打字照常運作（雙模式並存）
QUICK_REPLY_ITEMS = [
    ("📊 保單健診", "保單健診"),
    ("🏥 理賠協助", "理賠協助"),
    ("🧭 保單規劃", "保單規劃"),
    ("📋 主選單", "主選單"),
]


def build_quick_reply() -> QuickReply:
    """主要回覆附的快捷按鈕列（顯示在輸入框上方，不擋打字）。"""
    return QuickReply(
        items=[
            QuickReplyItem(
                action=MessageAction(label=_truncate(label, QUICK_REPLY_LABEL_LIMIT), text=text)
            )
            for label, text in QUICK_REPLY_ITEMS
        ]
    )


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
    """主選單分組：我的保障／規劃與商品／理賠／其他。"""
    contents = []
    contents += _menu_group("📊 我的保障", [
        _menu_button("📊 保單健診", "action=run_policy_checkup", primary=True, color="#2F855A"),
        _menu_button("🧾 保費體檢", "action=premium_checkup"),
        _menu_button("👨‍👩‍👧 家庭保單", "action=family_menu"),
        _menu_button("📸 上傳保單照片", "action=guide_upload_policy"),
    ])
    contents += _menu_group("🧭 規劃與商品", [
        _menu_button("🧭 保單規劃", "action=start_planning", primary=True, color="#2B6CB0"),
        _menu_button("🔍 商品查詢／比較", "action=product_categories"),
        _menu_button("💡 為什麼需要保險", "action=edu_menu"),
        _menu_button("📄 條款查詢", "action=terms_query"),
    ])
    contents += _menu_group("🏥 理賠", [
        _menu_button("🏥 理賠協助", "action=start_claim_assist", primary=True, color="#1F618D"),
    ])
    contents += _menu_group("⚙️ 其他", [
        _menu_button("🔄 同步保單", "action=sync_policies"),
        _menu_button("👨‍💼 找顧問", "action=contact_advisor"),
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
