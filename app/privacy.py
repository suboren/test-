"""隱私告知與同意（個資法告知義務）+ 刪除我的資料確認卡。

新好友 follow 時送告知卡；未同意前，涉及個人資料的功能
（保單健診、照片建檔、理賠預審、找顧問、推薦碼綁定）先引導同意，
公開條款查詢不受影響。同意狀態存 DB consents 表（見 app/db.py）。
輸入「隱私權」隨時查看告知內容；「刪除我的資料」二次確認後刪除。
"""
from linebot.v3.messaging import FlexContainer, FlexMessage

# 告知內容版本：內容有實質變更時更新日期，舊同意紀錄可辨識版本
PRIVACY_VERSION = "2026-12-16"

PRIVACY_NOTICE_TEXT = (
    "🔒 隱私告知與同意\n\n"
    "【蒐集目的】保單健診分析、就醫前理賠預審、繳費/續保提醒、"
    "顧問諮詢與客戶服務。\n"
    "【資料種類】LINE 帳號識別碼、保單照片辨識出的欄位"
    "（保單號碼僅存遮罩後末四碼，照片原圖不保存）、諮詢需求內容、互動紀錄。\n"
    "【保存期間】自您同意起，至您要求刪除或停止使用本服務為止。\n"
    "【存放位置】Google 試算表與 Cloud SQL 資料庫（Google Cloud 台灣機房），"
    "僅服務管理者與 Bot 系統可存取，不會提供給其他好友查看。\n"
    "【AI 處理】您的問題與保單摘要會傳送至 Google Gemini 產生回答，"
    "AI 回答僅供參考，實際保障以保單條款為準。\n"
    "【您的權利】隨時輸入「隱私權」查看本告知；輸入「刪除我的資料」"
    "可刪除您的全部資料（保單明細、諮詢紀錄、互動紀錄，顧問身分亦一併解除）。\n"
    "【聯絡方式】輸入「找顧問」或直接在此官方帳號留言聯繫。\n\n"
    "未同意前仍可使用公開條款查詢；保單健診、照片建檔、理賠預審等"
    "涉及個人資料的功能，需同意後才能使用。"
)

DELETE_CONFIRM_TEXT = (
    "⚠️ 確定要刪除您的全部資料嗎？\n\n"
    "將刪除：保單明細、諮詢需求紀錄、保單與互動紀錄、標籤與理賠預審紀錄。\n"
    "若您是顧問，顧問身分與推薦碼將一併解除，綁定的客戶也會解除綁定。\n"
    "刪除後無法復原；之後使用健診等功能需重新同意並重新建檔。"
)


def _flex(alt: str, bubble: dict) -> FlexMessage:
    return FlexMessage(alt_text=alt[:400], contents=FlexContainer.from_dict(bubble))


def _text(t: str, **kw) -> dict:
    d = {"type": "text", "text": str(t)[:2000], "wrap": True}
    d.update(kw)
    return d


def _section(title: str, body: str) -> list:
    return [
        _text(title, weight="bold", size="sm", color="#1B4F72", margin="md"),
        _text(body, size="sm", color="#34495E"),
    ]


def build_privacy_card(consented: bool = False) -> FlexMessage:
    """隱私告知卡：未同意時附「同意」按鈕，已同意顯示狀態。"""
    body = []
    body += _section("蒐集目的", "保單健診分析、就醫前理賠預審、繳費/續保提醒、顧問諮詢與客戶服務。")
    body += _section("資料種類", "LINE 帳號識別碼、保單照片辨識欄位（保單號碼僅存遮罩末四碼，照片原圖不保存）、諮詢需求內容、互動紀錄。")
    body += _section("保存期間", "自您同意起，至您要求刪除或停止使用本服務為止。")
    body += _section("存放位置", "Google 試算表與 Cloud SQL 資料庫（Google Cloud 台灣機房），僅服務管理者與 Bot 系統可存取，不會提供給其他好友查看。")
    body += _section("AI 處理", "您的問題與保單摘要會傳送至 Google Gemini 產生回答，AI 回答僅供參考，實際保障以保單條款為準。")
    body += _section("您的權利", "輸入「隱私權」隨時查看本告知；輸入「刪除我的資料」可刪除全部資料（顧問身分亦一併解除）。")
    body += _section("聯絡方式", "輸入「找顧問」或直接在此官方帳號留言聯繫。")
    if consented:
        body.append(_text("✅ 您已同意本告知，可使用全部功能。", size="sm",
                          color="#117864", weight="bold", margin="lg"))
        buttons = [{
            "type": "button", "style": "secondary", "height": "sm",
            "action": {"type": "message", "label": "🗑️ 刪除我的資料", "text": "刪除我的資料"},
        }]
    else:
        body.append(_text("未同意前仍可使用公開條款查詢；保單健診、照片建檔、理賠預審等涉及個人資料的功能，需同意後才能使用。",
                          size="xs", color="#888888", margin="lg"))
        buttons = [
            {
                "type": "button", "style": "primary", "color": "#117864", "height": "sm",
                "action": {"type": "postback", "label": "✅ 同意並開始使用",
                           "data": "action=privacy_consent", "displayText": "我同意"},
            },
            {
                "type": "button", "style": "secondary", "height": "sm",
                "action": {"type": "message", "label": "📄 先看條款查詢", "text": "條款查詢"},
            },
        ]
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#1B4F72",
                   "paddingAll": "16px",
                   "contents": [_text("🔒 隱私告知與同意", color="#FFFFFF",
                                      weight="bold", size="lg"),
                                _text(f"版本 {PRIVACY_VERSION}", color="#D0E1F9", size="xs")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": buttons},
    }
    return _flex("🔒 隱私告知與同意", bubble)


def build_delete_confirm_card(is_agent: bool = False) -> FlexMessage:
    """刪除我的資料二次確認卡。"""
    lines = [
        _text("將刪除您的全部資料：保單明細、諮詢需求紀錄、保單與互動紀錄、標籤與理賠預審紀錄。",
              size="sm", color="#2C3E50"),
    ]
    if is_agent:
        lines.append(_text("⚠️ 您目前是顧問：顧問身分與推薦碼將一併解除，綁定的客戶也會解除綁定。",
                           size="sm", color="#B03A2E", weight="bold", margin="md"))
    lines.append(_text("刪除後無法復原；之後使用健診等功能需重新同意並重新建檔。",
                       size="sm", color="#34495E", margin="md"))
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#B03A2E",
                   "paddingAll": "16px",
                   "contents": [_text("🗑️ 刪除我的資料", color="#FFFFFF",
                                      weight="bold", size="lg")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": lines},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px",
                   "contents": [
                       {"type": "button", "style": "primary", "color": "#B03A2E",
                        "height": "sm",
                        "action": {"type": "postback", "label": "確定刪除",
                                   "data": "action=delete_my_data_confirm",
                                   "displayText": "確定刪除我的資料"}},
                       {"type": "button", "style": "secondary", "height": "sm",
                        "action": {"type": "postback", "label": "取消，保留資料",
                                   "data": "action=delete_my_data_cancel",
                                   "displayText": "取消刪除"}},
                   ]},
    }
    return _flex("🗑️ 刪除我的資料確認", bubble)
