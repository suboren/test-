"""個人保障直答與意圖確認（Lin 2026-12-17 指示）。

使用者打「住院日額」這類不在主選單的問題時，舊路由會落入條款問答、
跳出「請選擇要查詢的保單商品」，答非所問。本模組負責：
1. 個人保障類關鍵字（住院日額/實支實付/癌症給付/身故保障/我的保額…）
   → 用該好友自己已建檔的保障彙總（實際給付優先）或保單明細直接回答金額，
     白話分層：圖示卡 + 短答，詳情點開看，並標示資料來源。
   沒有建檔資料就明講缺資料並引導截圖建檔/保單健診，不跳條款選單。
2. 保險相關但無法判斷意圖 → 先確認意圖（查我的保障/查商品條款/找顧問），
   不亂猜亂答；與保險無關的問題明說無此資訊，不硬套意圖確認卡。

明確條款問題（提到條款/商品名/保險公司，或已在條款查詢流程）的判定
在 main.py，本模組只做個人保障分類與回答組裝；金額一律來自建檔資料，
不捏造、不引用無關商品條款。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from linebot.v3.messaging import FlexContainer, FlexMessage

from app import plain_reply
from app.benefit_summary import BenefitItem, BenefitSummary, format_amount

# 理賠試算訊號：帶自費/天數/試算/理賠字眼的是理賠估算，走理賠協助，
# 不攔截成個人保障直答（例：「住院手術可以賠多少？自費6萬住2天」）。
_CLAIM_ESTIMATE_RE = re.compile(
    r"(試算|理賠|可以賠|能賠|可賠|自費|住\s*\d+\s*天|住院\s*\d+\s*天)")


@dataclass(frozen=True)
class PersonalQuery:
    code: str
    title: str
    icon: str
    category: Optional[str] = None  # 保障彙總類別；None=總覽/保費等特殊
    label_keywords: tuple = ()      # 彙總項目標籤篩選（空=整類別）
    unit: Optional[str] = None      # daily=只看日額項目


# 順序：專門在前（癌症日額先於住院日額、意外身故先於身故）
_RULES: List[tuple] = [
    (re.compile(r"癌症.*日額|日額.*癌症"),
     PersonalQuery("cancer_daily", "癌症住院日額", "🎗️", "癌症保障",
                   ("日額",), unit="daily")),
    (re.compile(r"住院日額|日額|住院一天(給|賠)?多少|每天住院"),
     PersonalQuery("daily", "住院日額", "🏥", "住院日額", ("日額",),
                   unit="daily")),
    (re.compile(r"實支實付|實支|雜費|醫療實支|病房費"),
     PersonalQuery("real_expense", "醫療實支實付", "🏥", "醫療實支")),
    (re.compile(r"意外身故|意外失能|意外保障|意外給付|意外險保額|意外保額"),
     PersonalQuery("accident", "意外保障", "⚠️", "意外保障")),
    (re.compile(r"癌症給付|癌症保障|防癌|初次罹癌|罹癌|癌症一次|癌症保額"),
     PersonalQuery("cancer", "癌症保障", "🎗️", "癌症保障")),
    (re.compile(r"重大傷病|重大疾病|特定傷病"),
     PersonalQuery("critical", "重大傷病保障", "🩺", "重大傷病")),
    (re.compile(r"長照|長期照護|長期照顧|失能扶助"),
     PersonalQuery("ltc", "長期照護保障", "🦽", "長期照護")),
    (re.compile(r"身故保障|身故給付|一般身故|身故保額|壽險保額|喪葬"),
     PersonalQuery("death", "身故保障", "👨‍👩‍👧", "身故保障")),
    (re.compile(r"手術給付|手術定額|手術保障"),
     PersonalQuery("surgery", "手術給付", "🔪", "醫療實支", ("手術",))),
    (re.compile(r"醫療保障|醫療險保額|住院保障|住院給付"),
     PersonalQuery("medical", "醫療保障", "🏥", "醫療實支")),
    (re.compile(r"年繳保費|保費多少|我繳多少|每年繳多少|一年繳多少|保費總共"),
     PersonalQuery("premium", "年繳保費", "🧾")),
    (re.compile(r"我的保額|我有多少|我的保障|保障有多少|保額多少|"
                r"我保了什麼|我的給付|保障總覽|我的保險有多少|查我的保障"),
     PersonalQuery("overview", "我的保障總覽", "🛡️")),
]

OVERVIEW_QUERY = PersonalQuery("overview", "我的保障總覽", "🛡️")


def classify_personal_query(text: str) -> Optional[PersonalQuery]:
    """個人保障類問題回 PersonalQuery；非此類（含理賠試算）回 None。"""
    t = (text or "").strip()
    if not t:
        return None
    # 「查我的保障」是確認意圖後的可點/可打指令，視為總覽（不被試算規則擋）
    if t == "查我的保障":
        return OVERVIEW_QUERY
    if _CLAIM_ESTIMATE_RE.search(t):
        return None
    for pattern, query in _RULES:
        if pattern.search(t):
            return query
    return None


def owner_label(display_name: str = "") -> str:
    """「這是 ○○ 的…」的稱呼；取不到顯示名稱用「您」。"""
    name = (display_name or "").strip()
    return name if name else "您"


# ---------------------------------------------------------------- 回答組裝
@dataclass
class PersonalAnswer:
    found: bool
    short_text: str
    detail_text: str
    card: FlexMessage
    source: str = ""


def _text(t: str, **kw) -> dict:
    node = {"type": "text", "text": str(t)[:2000], "wrap": True}
    node.update(kw)
    return node


def _card(query: PersonalQuery, display_name: str, lines: List[str],
          source: str, found: bool) -> FlexMessage:
    owner = owner_label(display_name)
    body = [_text(line, size="sm", color="#2C3E50") for line in lines]
    footer = plain_reply.detail_buttons("personal") if found else [
        {"type": "button", "style": "primary", "height": "sm",
         "color": "#2F855A",
         "action": {"type": "message", "label": "📊 保單健診",
                    "text": "保單健診"}},
        {"type": "button", "style": "secondary", "height": "sm",
         "action": {"type": "message", "label": "👨‍💼 找顧問",
                    "text": "找顧問"}},
    ]
    footer.append(_text(source, size="xs", color="#808B96"))
    return FlexMessage(
        alt_text=f"{query.icon} {query.title}：{lines[0] if lines else ''}"[:400],
        contents=FlexContainer.from_dict({
            "type": "bubble", "size": "mega",
            "header": {"type": "box", "layout": "vertical",
                       "backgroundColor": "#1B4F72", "paddingAll": "16px",
                       "contents": [
                           _text(f"{query.icon} {query.title}",
                                 color="#FFFFFF", weight="bold", size="lg"),
                           _text(f"這是{owner}的保障" if owner != "您"
                                 else "這是您的保障",
                                 color="#D6EAF8", size="sm"),
                       ]},
            "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                     "paddingAll": "16px", "contents": body},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                       "paddingAll": "12px", "contents": footer},
        }))


def _benefit_items(query: PersonalQuery,
                   bs: Optional[BenefitSummary]) -> List[BenefitItem]:
    if not bs:
        return []
    if query.code == "overview":
        return list(bs.items)
    if query.code == "daily":
        # 住院日額跨類別：疾病/意外/癌症日額都列，合計優先
        items = [i for i in bs.items if i.unit == "daily"]
        items.sort(key=lambda i: ("合計" not in i.label,
                                  "疾病" not in i.label, -i.amount))
        return items
    items = [i for i in bs.items if i.category == query.category]
    if query.label_keywords:
        items = [i for i in items
                 if any(kw in i.label for kw in query.label_keywords)]
    if query.unit:
        items = [i for i in items if i.unit == query.unit]
    # 代表額（headline）排第一，其餘依金額大到小
    head = bs.headline(query.category) if query.category else None
    items.sort(key=lambda i: (i is not head, -i.amount))
    return items


def _overview_lines(bs: BenefitSummary) -> List[str]:
    lines = []
    for category in bs.by_category():
        head = bs.headline(category)
        if head is not None and head.unit == "lump":
            lines.append(f"• {category}：{head.label} {format_amount(head)}")
    daily = [i for i in bs.items if i.unit == "daily"]
    for item in daily[:3]:
        lines.append(f"• {item.label}：{format_amount(item)}")
    if bs.annual_premium_twd:
        lines.append(f"• 年繳保費：{bs.annual_premium_twd:,.0f} 元（含外幣換算）")
    if bs.policy_count:
        lines.append(f"• 已建檔保單：{bs.policy_count} 張")
    return lines


# 保單明細（Sheets/DB 列）fallback：類別 → 險種名稱關鍵字
_ROW_KEYWORDS: Dict[str, tuple] = {
    "daily": ("日額",),
    "real_expense": ("實支", "雜費", "住院醫療"),
    "cancer": ("癌症", "防癌"),
    "accident": ("意外", "傷害"),
    "death": ("壽險", "終身壽", "定期壽"),
    "critical": ("重大傷病", "重大疾病", "特定傷病"),
    "ltc": ("長照", "長期照護", "失能扶助"),
    "surgery": ("手術",),
    "medical": ("醫療", "住院", "實支"),
}


def _row_lines(query: PersonalQuery, rows: List[dict]) -> List[str]:
    from app.preclaim_calc import mask_policy_number, parse_amount
    keywords = _ROW_KEYWORDS.get(query.code, ())
    lines = []
    for row in rows or []:
        plan = str(row.get("險種名稱", "") or "")
        amount_raw = str(row.get("保額/計畫別", "") or "")
        if query.code != "overview" and not (
                any(kw in plan for kw in keywords)
                or (query.code == "daily" and "日額" in amount_raw)):
            continue
        insurer = str(row.get("保險公司", "") or "")
        no = mask_policy_number(str(row.get("保單號碼", "") or ""))
        amount = parse_amount(amount_raw)
        if amount is not None:
            amount_text = (f"{amount:,.0f} 元/天" if query.code == "daily"
                           and amount < 100_000 else
                           f"{amount / 10_000:,.1f} 萬元" if amount >= 10_000
                           else f"{amount:,.0f} 元")
        else:
            amount_text = amount_raw or "額度未標示"
        suffix = f"（保單 {no}）" if no else ""
        lines.append(f"• {insurer} {plan}{suffix}：{amount_text}")
    return lines[:8]


def build_personal_answer(query: PersonalQuery, *,
                          display_name: str = "",
                          benefit_summary: Optional[BenefitSummary] = None,
                          policy_rows: Optional[List[dict]] = None,
                          summary: Any = None) -> PersonalAnswer:
    """依該好友建檔資料組回答；查無資料 found=False 並引導建檔。

    資料優先序：保障彙總（實際給付）> 保單明細（保額口徑，標示口徑差異）。
    summary 為 UserPolicySummary（保費/總覽 fallback），可為 None。
    """
    owner = owner_label(display_name)
    bs = benefit_summary
    lines: List[str] = []
    source = ""

    if query.code == "premium":
        if bs and bs.annual_premium_twd:
            lines = [f"• 年繳保費：{bs.annual_premium_twd:,.0f} 元（含外幣換算）"]
            source = "※ 依您建檔的保障彙總報表，實際以保單為準。"
        elif summary is not None and getattr(summary, "matched_rows", 0):
            lines = [f"• 推估總年繳保費：約 "
                     f"{summary.estimated_annual_premium:,.0f} 元"]
            source = "※ 依您建檔保單明細推估，實際以保單為準。"
    elif query.code == "overview" and bs:
        lines = _overview_lines(bs)
        source = "※ 依您建檔的保障彙總（實際給付），實際給付以保單條款為準。"
    else:
        items = _benefit_items(query, bs)
        if items:
            lines = [f"• {i.label}：{format_amount(i)}" for i in items[:8]]
            source = "※ 依您建檔的保障彙總（實際給付），實際給付以保單條款為準。"

    if not lines and policy_rows:
        lines = _row_lines(query, policy_rows)
        if lines:
            source = ("※ 依您建檔的保單明細（保額口徑，可能與實際給付不同）；"
                      "傳保障彙總截圖建檔後可改依實際給付回答。")

    if not lines:
        short = (f"查不到{owner}的「{query.title}」建檔資料，"
                 "我先不亂猜金額 🙏\n"
                 "傳「保障彙總」截圖給我即可自動建檔（請遮住姓名、"
                 "身分證字號、保單號碼），或傳保單照片建檔；"
                 "也可以先輸入「保單健診」看目前已建檔的保障。")
        card_lines = [
            f"目前還查不到「{query.title}」的建檔資料。",
            "📸 傳保障彙總截圖（遮住姓名、身分證字號、保單號碼）"
            "即可自動建檔，之後直接問我就能回答金額。",
            "或傳保單首頁/保障明細表照片建檔。",
        ]
        return PersonalAnswer(
            found=False, short_text=short, detail_text=short,
            card=_card(query, display_name, card_lines,
                       "※ 沒有建檔資料時不估算金額，避免給錯數字。",
                       found=False),
            source="no_data")

    headline = lines[0].lstrip("• ")
    short = f"{query.icon} {owner}的{query.title}：{headline}\n{source}"
    detail = "\n".join(
        [f"{query.icon} {owner}的{query.title}（全部建檔項目）"] + lines
        + [source, "想看整體缺口，輸入「保單健診」；"
                   "想查某張商品的條款寫法，輸入「條款查詢」。"])
    return PersonalAnswer(
        found=True, short_text=short, detail_text=detail,
        card=_card(query, display_name, lines, source, found=True),
        source=source)


# ---------------------------------------------------------------- 意圖確認
def build_clarify_card(question: str = "") -> FlexMessage:
    """無法判斷意圖時先確認，不亂猜：查我的保障／查商品條款／找顧問。"""
    def btn(label, intent, primary=False):
        return {"type": "button", "height": "sm",
                "style": "primary" if primary else "secondary",
                "action": {"type": "postback", "label": label,
                           "data": urlencode({"action": "clarify_intent",
                                              "intent": intent}),
                           "displayText": label.split(" ", 1)[-1]}}
    body = [_text("不太確定您想查詢哪一項，若需要協助可以點下面選項：",
                  weight="bold", size="md", color="#1B4F72")]
    if question:
        body.append(_text(f"您剛傳的訊息：「{question[:60]}」", size="sm",
                          color="#5D6D7E"))
    body.append(_text("• 查我的保障：用您建檔的資料回答金額\n"
                      "• 查商品條款：看某張商品條款怎麼寫\n"
                      "• 找顧問：真人協助您", size="sm", color="#2C3E50"))
    return FlexMessage(
        alt_text=("不太確定您想查詢哪一項：查我的保障、查商品條款，"
                  "還是找顧問，點卡片按鈕即可"),
        contents=FlexContainer.from_dict({
            "type": "bubble", "size": "mega",
            "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                     "paddingAll": "16px", "contents": body},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                       "paddingAll": "12px",
                       "contents": [btn("🛡️ 查我的保障", "personal", True),
                                    btn("📄 查商品條款", "terms"),
                                    btn("👨‍💼 找顧問", "advisor")]},
        }))


# ---------------------------------------------------------------- 保險相關性
# 意圖確認卡只用在保險相關但模糊的問題；無關問題（圍棋教學、天氣、食譜…）
# 明說無此資訊。關鍵字寧可寬鬆：沾到保險/醫療/財務規劃語彙就視為相關，
# 交給意圖確認或後續流程，不誤擋。
_INSURANCE_RELATED_RE = re.compile(
    r"(保險|保單|保障|保費|保額|理賠|條款|給付|賠|日額|實支|住院|手術|"
    r"醫療|癌症|防癌|重大傷病|重大疾病|特定傷病|意外|身故|失能|長照|"
    r"長期照護|壽險|儲蓄|年金|退休|規劃|顧問|健診|等待期|除外|續保|"
    r"解約|宣告利率|增值|繳費|投保|核保|受益人|要保人|被保險人|附約|"
    r"主約|旅平|車險|火險|地震險|寵物險|責任險|財產險|健康險|疾病|"
    r"生病|住院|開刀|治療|診斷|收據|自費|病房|門診|急診|骨折|失能|"
    r"喪葬|遺產|家庭.*保障|預算.*保障|保障.*預算|買.*險|險種|商品比較|"
    r"人壽|產險|金管會|保險公司|業務員)")

_GREETING_RE = re.compile(
    r"^(你好|您好|哈囉|hello|hi|早安|午安|晚安|謝謝|感謝|辛苦了|在嗎)[\s!！。~～]*$",
    re.IGNORECASE)

NO_INFO_TEXT = ("這方面我沒有資訊 🙏 目前我主要協助查詢個人保障與商品條款，"
                "若您有需要，也可以直接點選下方選單或輸入問題喔。")
GREETING_TEXT = ("您好！我是保險助理 Carol 😊 有保單保障或商品條款想查，"
                 "隨時跟我說喔。")


def is_insurance_related(text: str) -> bool:
    """問題是否與保險相關（寬鬆判定，沾邊就交給意圖確認，不誤擋）。"""
    return bool(_INSURANCE_RELATED_RE.search((text or "").strip()))


def is_greeting(text: str) -> bool:
    return bool(_GREETING_RE.match((text or "").strip()))
