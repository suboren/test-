from typing import Iterable, List
from urllib.parse import urlencode

from linebot.v3.messaging import FlexContainer, FlexMessage

BUTTONS_PER_BUBBLE = 8
MAX_BUBBLES = 12  # LINE carousel 上限
LABEL_LIMIT = 40  # Flex 按鈕 label 上限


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
                {"type": "separator", "margin": "md"},
                {
                    "type": "button",
                    "style": "link",
                    "height": "sm",
                    "action": {
                        "type": "postback",
                        "label": "👨‍💼 預約保單健診 / 聯絡專人",
                        "data": "action=contact_advisor",
                        "displayText": "我想預約專人進行保單健診",
                    },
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
