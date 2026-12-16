"""《個資告知與免責聲明》+ 刪除我的資料確認卡。

新好友 follow 時送告知卡；未同意前，涉及個人資料的功能
（保單健診、照片建檔、理賠預審、找顧問、推薦碼綁定）先引導同意，
公開條款查詢不受影響。同意狀態存 DB consents 表（見 app/db.py）。
輸入「隱私權」隨時查看告知內容；「刪除我的資料」二次確認後刪除。
"""
from linebot.v3.messaging import FlexContainer, FlexMessage

# 告知內容版本：內容有實質變更時更新日期，舊同意紀錄可辨識版本
PRIVACY_VERSION = "2026-12-16"

PRIVACY_NOTICE_TEXT = (
    "🔒 個資告知與免責聲明\n\n"
    "【上傳提醒】請勿上傳身分證、病歷、診斷證明書或完整保單封面；"
    "系統僅需險種明細頁（保障內容一覽表），上傳前請塗掉姓名、身分證字號、"
    "地址。點擊同意即代表授權透過 AI 進行去識別化保單分析"
    "（文字送 AI 前先遮罩個資；照片僅在記憶體中辨識、不保存原圖）。\n"
    "【蒐集目的】保單健診分析、就醫前理賠預審、繳費/續保提醒、"
    "顧問諮詢與客戶服務。\n"
    "【資料種類】LINE 帳號識別碼、保單照片辨識出的欄位"
    "（保單號碼僅存遮罩後末四碼，照片原圖不保存）、諮詢需求內容、互動紀錄。\n"
    "【保存期間】自您同意起，至您要求刪除或停止使用本服務為止。\n"
    "【存放位置】Google 試算表與 Cloud SQL 資料庫（Google Cloud 台灣機房），"
    "僅服務管理者與 Bot 系統可存取，不會提供給其他好友查看。\n"
    "【AI 處理】您的問題與保單摘要經去識別化遮罩後傳送至 Google Gemini "
    "產生回答。AI 回答僅供參考，非投保建議、非理賠保證，"
    "實際承保與理賠以保單條款及保險公司核定為準。\n"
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
    body += _section("⚠️ 上傳提醒", "請勿上傳身分證、病歷、診斷證明書或完整保單封面；系統僅需險種明細頁，上傳前請塗掉姓名、身分證字號、地址。同意即代表授權透過 AI 進行去識別化保單分析（文字送 AI 前先遮罩；照片僅在記憶體辨識、不保存原圖）。")
    body += _section("蒐集目的", "保單健診分析、就醫前理賠預審、繳費/續保提醒、顧問諮詢與客戶服務。")
    body += _section("資料種類", "LINE 帳號識別碼、保單照片辨識欄位（保單號碼僅存遮罩末四碼，照片原圖不保存）、諮詢需求內容、互動紀錄。")
    body += _section("保存期間", "自您同意起，至您要求刪除或停止使用本服務為止。")
    body += _section("存放位置", "Google 試算表與 Cloud SQL 資料庫（Google Cloud 台灣機房），僅服務管理者與 Bot 系統可存取，不會提供給其他好友查看。")
    body += _section("AI 處理與免責", "問題與保單摘要經去識別化遮罩後傳送至 Google Gemini 產生回答。AI 回答僅供參考，非投保建議、非理賠保證，實際承保與理賠以保單條款及保險公司核定為準。")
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
                   "contents": [_text("🔒 個資告知與免責聲明", color="#FFFFFF",
                                      weight="bold", size="lg"),
                                _text(f"隱私告知・版本 {PRIVACY_VERSION}", color="#D0E1F9", size="xs")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": buttons},
    }
    return _flex("🔒 個資告知與免責聲明", bubble)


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


DISCLAIMER_TEXT = (
    "⚖️ 法律免責聲明\n\n"
    "1. 本服務為保險資訊整理與教育工具，AI 回答僅供參考，"
    "不構成投保、解約、換約或投資建議，亦非理賠保證。\n"
    "2. 實際承保條件、保費、給付項目與理賠結果，以各保險公司正式保單條款"
    "及核保/理賠核定為準；條款若有改版，以保險公司最新公告為準。\n"
    "3. 試算金額（健診缺口、理賠預審、保費體檢機會成本、保單規劃分配）"
    "為依建檔資料與假設條件之估算，假設已明標，非保證收益或給付。\n"
    "4. 解約/換約前請先完成健康告知檢核並確認新保單核保通過，"
    "避免保障空窗期；本服務不代為辦理投保、解約或理賠申請。\n"
    "5. 個資處理：文字送 AI 前先去識別化遮罩；照片僅在記憶體中辨識、"
    "不保存原圖，保單號碼僅存遮罩末四碼。請勿上傳身分證、病歷或"
    "完整保單封面。資料存放於 Google 試算表與 Cloud SQL（台灣機房），"
    "輸入「刪除我的資料」可刪除全部資料。\n"
    "6. 商品特色與比較依條款整理並標註頁碼，僅供了解差異，"
    "不推薦購買特定商品；投保前請詳閱條款並洽合格業務人員。\n"
    "7. 本聲明版本 " + PRIVACY_VERSION + "；輸入「隱私權」查看個資告知，"
    "輸入「找顧問」聯繫專人。"
)


def build_disclaimer_card() -> FlexMessage:
    """完整法律免責聲明卡（「免責聲明」指令）。"""
    bubble = {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": "#2E4053",
                   "paddingAll": "16px",
                   "contents": [_text("⚖️ 法律免責聲明", color="#FFFFFF",
                                      weight="bold", size="lg"),
                                _text(f"版本 {PRIVACY_VERSION}", color="#D0E1F9", size="xs")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px",
                 "contents": [_text(DISCLAIMER_TEXT, size="sm", color="#2C3E50")]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px",
                   "contents": [{
                       "type": "button", "style": "secondary", "height": "sm",
                       "action": {"type": "message", "label": "🔒 查看個資告知",
                                  "text": "隱私權"},
                   }]},
    }
    return _flex("⚖️ 法律免責聲明", bubble)
