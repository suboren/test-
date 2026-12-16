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
    ("🏥 理賠預審", "理賠預審"),
    ("📄 條款查詢", "條款查詢"),
    ("🔍 商品查詢", "商品查詢"),
    ("🧭 保單規劃", "保單規劃"),
    ("💡 為什麼要保險", "為什麼需要保險"),
    ("🧾 保費體檢", "保費體檢"),
    ("👨‍👩‍👧 家庭保單", "家庭保單"),
    ("📦 理賠懶人包", "理賠懶人包"),
    ("🔄 同步保單", "同步保單"),
    ("👨‍💼 找顧問", "找顧問"),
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


def build_insurance_main_menu() -> FlexMessage:
    bubble_dict = {
        "type": "bubble",
        "size": "mega",
        "header": {
            "type": "box",
            "layout": "vertical",
            "backgroundColor": "#1E3A5F",
            "paddingAll": "18px",
            "contents": [
                {"type": "text", "text": "🛡️ 智慧保險隨身助理", "color": "#FFFFFF", "weight": "bold", "size": "lg"},
                {
                    "type": "text",
                    "text": "請選擇服務項目，或直接輸入問題／傳送保單照片",
                    "color": "#D0E1F9",
                    "size": "xs",
                    "wrap": True,
                    "margin": "sm",
                },
            ],
        },
        "body": {
            "type": "box",
            "layout": "vertical",
            "spacing": "md",
            "paddingAll": "16px",
            "contents": [
                {"type": "text", "text": "常用快捷功能", "weight": "bold", "size": "sm", "color": "#555555"},
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#2F855A",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "📊 我的保單健診與保費摘要",
                        "data": "action=run_policy_checkup",
                        "displayText": "保單健診",
                    },
                },
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#2B6CB0",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "📸 上傳保單自動整理",
                        "data": "action=guide_upload_policy",
                        "displayText": "我想上傳保單照片進行整理",
                    },
                },
                {
                    "type": "button",
                    "style": "primary",
                    "color": "#1F618D",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "🏥 就醫前理賠預審",
                        "data": "action=start_preclaim",
                        "displayText": "理賠預審",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "📚 選擇／切換查詢的保單",
                        "data": "action=show_policy_selector",
                        "displayText": "切換保單",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "message",
                        "label": "📖 查詢等待期與理賠項目",
                        "text": "請幫我說明目前這份保單的疾病等待期是幾天，以及主要的理賠項目有哪些？",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "message",
                        "label": "🏥 理賠申請應備文件",
                        "text": "依照這份保單條款，申請理賠時需要準備哪些文件？",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "📄 條款查詢",
                        "data": "action=terms_query",
                        "displayText": "條款查詢",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "🔍 商品查詢／比較",
                        "data": "action=product_categories",
                        "displayText": "商品查詢",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "🧭 保單規劃（性別/年齡/預算）",
                        "data": "action=start_planning",
                        "displayText": "保單規劃",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "💡 為什麼需要保險",
                        "data": "action=edu_menu",
                        "displayText": "為什麼需要保險",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "🧾 保費體檢／無痛換約",
                        "data": "action=premium_checkup",
                        "displayText": "保費體檢",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "👨‍👩‍👧 家庭保單關係網",
                        "data": "action=family_menu",
                        "displayText": "家庭保單",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "📦 理賠申請懶人包",
                        "data": "action=claim_pack_start",
                        "displayText": "理賠懶人包",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "🔄 同步保單",
                        "data": "action=sync_policies",
                        "displayText": "同步保單",
                    },
                },
                {"type": "separator", "margin": "md"},
                {"type": "text", "text": "顧問功能", "weight": "bold", "size": "sm", "color": "#555555"},
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "🧑‍💼 顧問註冊",
                        "data": "action=register_agent",
                        "displayText": "顧問註冊",
                    },
                },
                {
                    "type": "button",
                    "style": "secondary",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "🎫 我的推薦碼",
                        "data": "action=my_referral",
                        "displayText": "我的推薦碼",
                    },
                },
                {
                    "type": "button",
                    "style": "link",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "👨‍💼 找顧問 / 預約專人健診",
                        "data": "action=contact_advisor",
                        "displayText": "我想預約專人進行保單健診",
                    },
                },
                {
                    "type": "button",
                    "style": "link",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "🧹 清除記憶",
                        "data": "action=clear_memory",
                        "displayText": "清除記憶",
                    },
                },
                {"type": "separator", "margin": "md"},
                {"type": "text", "text": "隱私與資料", "weight": "bold", "size": "sm", "color": "#555555"},
                {
                    "type": "button",
                    "style": "link",
                    "height": "sm",
                    "action": {"type": "message", "label": "🔒 隱私權告知", "text": "隱私權"},
                },
                {
                    "type": "button",
                    "style": "link",
                    "height": "sm",
                    "action": {"type": "message", "label": "📄 條款版本日期", "text": "條款版本"},
                },
                {
                    "type": "button",
                    "style": "link",
                    "height": "sm",
                    "action": {"type": "message", "label": "🗑️ 刪除我的資料", "text": "刪除我的資料"},
                },
            ],
        },
        "footer": {
            "type": "box",
            "layout": "vertical",
            "paddingAll": "10px",
            "contents": [
                {
                    "type": "text",
                    "text": "💡 輸入「選單」叫出功能、「切換保單」更換商品、「清除記憶」重新開始",
                    "size": "xxs",
                    "color": "#888888",
                    "align": "center",
                    "wrap": True,
                }
            ],
        },
    }
    return FlexMessage(alt_text="智慧保險隨身助理功能選單", contents=FlexContainer.from_dict(bubble_dict))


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
