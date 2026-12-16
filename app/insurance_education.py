"""「為什麼需要保險」教育內容：風險概念、無保險情境、常見疑慮換位思考。

原則：數字一律引用 checkup_evidence 並標來源；不恐嚇、不誇大、不保證理賠、
不推薦特定商品；疑慮回應先同理、指出背後真正擔心什麼，再用數字/情境回應，
最後給低壓下一步。公開教育內容，不需隱私同意（同商品查詢）。
自由輸入疑慮可用 Gemini 生成換位思考回應（prompt 限制同理、數字須引用
evidence、不得捏造保費/給付），無 Gemini 或失敗時用規則模板對應疑慮關鍵字。
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional
from urllib.parse import urlencode

from linebot.v3.messaging import FlexContainer, FlexMessage, TextMessage

from app import checkup_evidence as evidence
from app import config, plain_reply

logger = logging.getLogger("insurance-line-bot")

DISCLAIMER = ("⚠️ 這是觀念說明，不是投保建議，也不保證理賠；"
              "實際以保險公司條款與審核為準。")

TRIGGERS = (
    "為什麼需要保險", "為何需要保險", "為什麼要買保險", "為何要買保險",
    "需要保險嗎", "保險有什麼用", "保險的意義", "為什麼要保險",
    "沒保險會怎樣", "沒有保險會怎樣",
)


def is_trigger(text: str) -> bool:
    t = text.strip()
    return any(k in t for k in TRIGGERS)


# ---------------------------------------------------------------- 主題內容
def _why_text() -> str:
    return "\n".join([
        "💡 為什麼需要保險",
        "",
        "先講結論：保險不是投資，是用相對小的固定支出，把「一次就可能"
        "打垮家庭財務的大風險」轉嫁給保險公司，保護的是你的收入與家人。",
        "",
        "• 風險的特性：機率低、金額大。住院、癌症、意外失能不常發生，"
        "但發生一次的費用量級，遠超過一般家庭一年能存下的錢。",
        "• 自己存錢 vs 保險：存錢是線性累積，存到一半出事就前功盡棄；"
        "保險是第一天就把額度準備好，保費是為這份確定性付的錢。",
        "• 保的不是「會不會發生」，是「發生時家人怎麼辦」：醫療費誰付、"
        "收入中斷誰補、房貸與孩子的生活費從哪來。",
        "• 順序比金額重要：先保會讓家庭財務崩盤的風險（醫療、癌症、"
        "家庭支柱身故/失能），有餘力再談儲蓄與投資型商品。",
        "",
        "想看沒有保險實際會遇到什麼，點「沒有保險會怎樣」；"
        "想依你的年齡預算抓方向，點「保單規劃」。",
        DISCLAIMER,
    ])


def _without_text() -> str:
    lines = [
        "🌧️ 沒有保險，會遇到什麼狀況",
        "",
        "不是嚇你，是把費用量級攤開看，你自己判斷能不能承受：",
        "",
        "【住院手術】健保有給付，但病房差額、自費醫材、自費藥品不在"
        "部分負擔上限內，要自己付。",
    ]
    lines += evidence.evidence_lines("醫療險")
    lines += [
        "",
        "【癌症治療】新藥與新式療法常需自費先行，療程以年計。",
    ]
    lines += evidence.evidence_lines("癌症 / 重大傷病")
    lines += [
        "",
        "【意外失能】同時失去收入、增加照護支出，是雙重打擊。",
    ]
    lines += evidence.evidence_lines("意外險")
    lines += [
        "",
        "【家庭支柱身故】家人的支出不會跟著停。",
    ]
    lines += evidence.evidence_lines("壽險 / 儲蓄")
    lines += [
        "",
        "換位想：如果這些費用明天發生，你的存款能撐多久？會不會需要"
        "賣資產、借錢，或讓家人改變原本的人生計畫？保險處理的就是這個落差。",
        DISCLAIMER,
    ]
    return "\n".join(lines)


def _how_to_start_text() -> str:
    return "\n".join([
        "🧭 怎麼開始：三個原則",
        "",
        "1. 先醫療、後壽險、再儲蓄：先補住院醫療實支與癌症一次金，"
        "家庭支柱再補壽險/失能，保障到位後有餘才談儲蓄型商品。",
        "2. 預算原則：年保費抓年收入一成上下當參考，買不起全部就先買"
        "最關鍵的，不要因為想買齊而什麼都沒買。",
        "3. 趁健康時買：年齡越大保費越高，體況有變化還可能被加費或拒保；"
        "年輕健康是投保條件最好的時候。",
        "",
        "下一步（低壓、不用馬上決定）：",
        "• 還沒有保障 →「保單規劃」依性別/年齡/預算抓優先序",
        "• 已有保單 →「保單健診」看缺口在哪",
        "• 想問人 →「找顧問」聊聊，沒有購買義務",
        DISCLAIMER,
    ])


TOPICS: Dict[str, dict] = {
    "why": {"label": "💡 為什麼需要保險", "text": _why_text},
    "without": {"label": "🌧️ 沒有保險會怎樣", "text": _without_text},
    "concerns": {"label": "🤔 常見疑慮，換位思考", "text": None},
    "start": {"label": "🧭 怎麼開始", "text": _how_to_start_text},
}

# ---------------------------------------------------------------- 常見疑慮
# 每則：keywords（自由輸入對應）、empathy（先理解感受）、worry（背後真正擔心）、
# response（數字/情境回應）、next_step（低壓下一步）
CONCERNS: Dict[str, dict] = {
    "young": {
        "label": "我還年輕，用不到",
        "keywords": ("還年輕", "年輕用不到", "年紀輕", "身體很好", "很健康",
                     "不會生病", "用不到"),
        "empathy": "這個想法很正常，年輕時身體好、健保卡一年用沒幾次，"
                   "保險看起來確實像多花的錢。",
        "worry": "你真正擔心的，多半不是「要不要保」，而是「現在花這筆錢"
                 "值不值得、會不會排擠其他目標」。",
        "response": "換個角度：年輕正是保費最便宜、核保最容易的時候，"
                    "同樣的額度，30 歲買和 45 歲買保費差距明顯，"
                    "而且體況一旦有變化，可能加費甚至買不到。"
                    "年輕要保的不是小病，是那種一次就打亂人生計畫的大事——"
                    "意外和重大疾病不挑年齡，差別只在發生時有沒有準備。",
        "next_step": "不用一次買齊：先用小預算把醫療實支和意外補上，"
                     "點「保單規劃」看你的年齡預算怎麼配最划算。",
    },
    "scam": {
        "label": "保險都是騙人的",
        "keywords": ("騙人", "騙錢", "保險沒用", "保險無用", "理賠不到",
                     "都不賠", "拒賠", "保險很坑", "坑人"),
        "empathy": "會這樣想，通常是聽過或遇過理賠不順的經驗，那種"
                   "「繳了錢卻沒被照顧到」的感覺確實很差。",
        "worry": "你真正擔心的，是怕錢繳出去、需要時卻拿不回來，"
                 "資訊不對等讓人沒有安全感。",
        "response": "多數理賠爭議來自三件事：買的時候沒搞懂保障範圍、"
                    "等待期內發生、或除外責任。解法不是不買，而是買前"
                    "把條款看懂：保什麼、不保什麼、等待期多久、給付上限多少。"
                    "這個 Bot 的「條款查詢」和「商品比較」就是讓你先看懂再決定，"
                    "不用聽業務員單方面說法。",
        "next_step": "先點「商品查詢」看一款商品的特色與注意事項，"
                     "或直接問我條款問題，看懂了再評估，不用急著買。",
    },
    "expensive": {
        "label": "保費太貴，買不起",
        "keywords": ("太貴", "買不起", "沒錢買", "預算不夠", "保費高",
                     "繳不起", "負擔不起"),
        "empathy": "預算有限是真的，每個月要付的錢已經很多，"
                   "再加一筆保費壓力很有感。",
        "worry": "你真正擔心的，是怕買了之後繳不下去、半途解約更虧，"
                 "或是排擠到生活與儲蓄。",
        "response": "保險不用買齊才有用。預算有限時，優先序是醫療實支、"
                    "癌症一次金、意外，這三項用相對小的保費就能轉嫁"
                    "最大的費用風險；壽險和儲蓄型可以之後再補。"
                    "年保費抓年收入一成上下當參考，重點是繳得下去、"
                    "保障先到位，而不是額度買到滿。",
        "next_step": "點「保單規劃」輸入你的預算，它會直接告訴你這個預算"
                     "先買什麼、缺口多少，不假裝買得齊。",
    },
    "nhi": {
        "label": "有健保就夠了",
        "keywords": ("有健保", "健保就夠", "健保夠了", "健保很好"),
        "empathy": "台灣健保確實是世界級的好，小病和一般住院幾乎不用"
                   "擔心費用，這點完全同意。",
        "worry": "你真正擔心的，應該是「既然健保已經 cover 大部分，"
                 "再買醫療險是不是重複花錢」。",
        "response": "健保的缺口在自費項目：病房差額、自費醫材、自費藥品"
                    "不在部分負擔上限內。",
        "evidence": "醫療險",
        "next_step": "醫療險補的就是健保不付的那一段。點「沒有保險會怎樣」"
                     "看費用量級，再判斷你的存款能不能自己吸收。",
    },
    "wasted": {
        "label": "買了沒用到，很浪費",
        "keywords": ("沒用到", "用不到浪費", "浪費錢", "白繳", "沒出事",
                     "平安沒事", "還本"),
        "empathy": "繳了好幾年都沒申請理賠，會覺得錢像丟進水裡，"
                   "這感受很真實。",
        "worry": "你真正擔心的，是怕這筆錢長期來看「不划算」，"
                 "不如拿去投資或存起來。",
        "response": "換個框架：沒用到代表你平安，這正是我們希望的結果；"
                    "保費買的是「那幾年不用擔心大額支出」的確定性，"
                    "就像大樓管理費和滅火器，沒火災不代表白花。"
                    "如果在意保費回收，要分清保障型和儲蓄型是兩種工具："
                    "先把保障買足，有餘再用儲蓄型累積，不要用一張保單"
                    "同時期待最高保障和最高報酬。",
        "next_step": "點「保單健診」看你現有保障的缺口，先確認保障到位，"
                     "再談要不要調整成儲蓄型。",
    },
}

GENERIC_CONCERN = {
    "label": "對保險有疑慮",
    "empathy": "謝謝你直接說出疑慮，這比悶著不問好得多。",
    "worry": "多數人對保險的猶豫，背後是怕花錯錢、怕買了用不到、"
             "或怕需要時賠不到——這些擔心都合理。",
    "response": "保險的本質是風險轉嫁：用小額固定支出，換取大額風險"
                "發生時不打垮家庭財務。值不值得，取決於那個風險發生時"
                "你的存款能不能自己吸收。",
    "next_step": "可以點下面的主題慢慢看，或點「保單規劃」依你的年齡"
                 "預算抓方向，看完再決定，不用有壓力。",
}


def match_concern(text: str) -> Optional[str]:
    """自由輸入疑慮關鍵字對應；無對應回 None。"""
    for code, info in CONCERNS.items():
        if any(k in text for k in info["keywords"]):
            return code
    return None


def is_concern_text(text: str) -> bool:
    """是否為保險疑慮自由輸入（避免攔截一般條款問題）。

    命中疑慮關鍵字，且（提到保險/健保/保費，或本身就是強疑慮句式）才算。
    """
    t = text.strip()
    code = match_concern(t)
    if code is None:
        # 泛疑慮句式：我覺得保險…、保險真的…嗎
        return ("保險" in t and any(k in t for k in
                ("我覺得", "真的有必要", "有必要嗎", "值得嗎", "該買嗎")))
    if any(k in t for k in ("保險", "健保", "保費", "買")):
        return True
    return code in ("nhi", "wasted")  # 「有健保就夠了」「買了沒用到」本身即疑慮


TOPIC_SHORT = {
    "why": ("💡 為什麼需要保險\n"
            "🛡️ 保險不是投資，是出事時不用自己全付。\n"
            "🏥 住院、癌症、失能一次就可能花掉很多存款。\n"
            "👉 先保會打垮家庭財務的大事，再談儲蓄。\n"
            "👇 點「看詳細說明」慢慢看。"),
    "without": ("🌧️ 沒有保險會怎樣\n"
                "🏥 住院自費：病房差額、自費醫材要自己付。\n"
                "🎗️ 癌症自費藥：一年可能上百萬。\n"
                "👨‍👩‍👧 家人生活費：一年約 89 萬（主計總處）。\n"
                "🤔 存款能撐多久？點「看詳細說明」看數字和來源。"),
    "start": ("🧭 怎麼開始\n"
              "1️⃣ 先醫療，再壽險，最後儲蓄。\n"
              "2️⃣ 年保費抓年收入一成上下，繳得下去最重要。\n"
              "3️⃣ 趁健康時買，比較便宜也比較好買。\n"
              "👇 點「保單規劃」依年齡預算抓方向。"),
}


def topic_short_text(topic: str) -> str:
    return plain_reply.short_text(TOPIC_SHORT.get(topic, TOPIC_SHORT["why"]))


def topic_detail_text(topic: str) -> str:
    info = TOPICS.get(topic)
    if not info or info["text"] is None:
        return topic_short_text(topic)
    return plain_reply.plainify(plain_reply.dedupe_lines(info["text"]()))


def concern_short_text(code: Optional[str]) -> str:
    info = CONCERNS.get(code or "", GENERIC_CONCERN)
    lines = [f"🤔 {info['label']}",
             "💬 " + info["empathy"].split("。")[0] + "。",
             "🪞 換位想：" + info["worry"].split("。")[0] + "。",
             "👉 " + info["next_step"].split("。")[0] + "。",
             "👇 點「看詳細說明」看完整回應和數字來源。"]
    return plain_reply.short_text("\n".join(lines))


def concern_text(code: Optional[str]) -> str:
    info = CONCERNS.get(code or "", GENERIC_CONCERN)
    lines = [
        f"🤔 {info['label']}",
        "",
        info["empathy"],
        "",
        f"【換位想】{info['worry']}",
        "",
        info["response"],
    ]
    if info.get("evidence"):
        lines += evidence.evidence_lines(info["evidence"])
    lines += ["", f"【低壓下一步】{info['next_step']}", DISCLAIMER]
    return plain_reply.plainify(plain_reply.dedupe_lines("\n".join(lines)))


def respond_to_concern(text: str) -> str:
    """疑慮短回應：規則短版為準，Gemini 只補一句同理話。

    完整換位思考與數字來源改點「看詳細說明」展開（concern_text）。
    """
    code = match_concern(text)
    short = concern_short_text(code)
    if not config.gemini_configured():
        return short
    prompt = (
        "你是保險教育助理，使用者對保險有疑慮。請用繁體中文換位思考回應："
        "先同理對方感受，指出背後真正擔心什麼，再用數字或情境回應，"
        "最後給一個低壓下一步（看主題/保單規劃/健診/找顧問聊聊）。"
        "嚴禁恐嚇行銷、貶低使用者、推薦特定商品購買、保證理賠；"
        "嚴禁捏造保費或給付數字，需要數字只能引用下列數字依據並標來源。"
        "不要用術語（風險轉嫁、配置、門檻、基準下限）。\n"
        f"{evidence.evidence_prompt_text()}\n"
        f"使用者原話：{text}\n"
        "只輸出 1 句同理話，45 字以內，不要重述短結論。")
    try:
        response = config.generate_content(prompt)
        ai_text = (getattr(response, "text", "") or "").strip()
        sentence = next((ln.strip() for ln in ai_text.splitlines() if ln.strip()), "")
        sentence = sentence.split("。")[0].strip()
        if sentence:
            return plain_reply.short_text(
                short + "\n💬 " + plain_reply.plainify(sentence)[:60] + "。",
                max_lines=7)
    except Exception:
        logger.exception("疑慮 Gemini 回應失敗，改用規則短版")
    return short


# -+ Flex 卡片
def _text(t: str, **kw) -> dict:
    node = {"type": "text", "text": t, "wrap": True}
    node.update(kw)
    return node


def _button(label: str, data: str, display: str, primary: bool = False) -> dict:
    return {"type": "button", "style": "primary" if primary else "secondary",
            "height": "sm",
            "action": {"type": "postback", "label": label[:40], "data": data,
                       "displayText": display[:300]}}


def _flex(alt: str, bubble: dict) -> FlexMessage:
    return FlexMessage(alt_text=alt, contents=FlexContainer.from_dict(bubble))


def _card(title: str, subtitle: str, buttons: List[dict],
          footer: str = "點選主題，或直接打字說出你的疑慮") -> FlexMessage:
    return _flex(title, {
        "type": "bubble", "size": "mega",
        "header": {"type": "box", "layout": "vertical",
                   "backgroundColor": "#1B4F72", "paddingAll": "16px",
                   "contents": [_text(title, color="#FFFFFF", weight="bold",
                                      size="md"),
                                _text(subtitle, color="#D6EAF8", size="sm",
                                      margin="xs")]},
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "14px", "contents": buttons},
        "footer": {"type": "box", "layout": "vertical", "paddingAll": "10px",
                   "contents": [_text(footer, size="xxs", color="#888888",
                                      align="center")]},
    })


def build_topic_card() -> FlexMessage:
    buttons = [
        _button(info["label"],
                urlencode({"action": "edu_topic", "topic": code}),
                info["label"].split(" ", 1)[-1])
        for code, info in TOPICS.items()
    ]
    return _card("💡 為什麼需要保險",
                 "先理解，再決定；看完沒有購買義務", buttons)


def build_concern_card() -> FlexMessage:
    buttons = [
        _button(f"🤔 {info['label']}",
                urlencode({"action": "edu_concern", "code": code}),
                info["label"])
        for code, info in CONCERNS.items()
    ]
    return _card("🤔 常見疑慮，換位思考",
                 "你的擔心，多半也是大家的擔心", buttons)


def build_next_step_card(include_detail: bool = False) -> FlexMessage:
    """主題/疑慮內容後的下一步：規劃、健診、找顧問、回主題。"""
    buttons = (plain_reply.detail_buttons("education")
               if include_detail else []) + [
        _button("🧭 保單規劃（年齡/預算）",
                urlencode({"action": "start_planning"}), "保單規劃",
                primary=True),
        _button("📊 保單健診（看缺口）",
                urlencode({"action": "run_policy_checkup"}), "保單健診"),
        _button("👨‍💼 找顧問聊聊",
                urlencode({"action": "contact_advisor"}), "找顧問"),
        _button("💡 回到主題選單",
                urlencode({"action": "edu_menu"}), "為什麼需要保險"),
    ]
    return _card("下一步，想先看哪個？", "低壓探索，不用馬上決定", buttons,
                 footer="也可直接打字說出你的疑慮")


def messages_for_topic(topic: str) -> List:
    if topic == "concerns":
        return [build_concern_card()]
    info = TOPICS.get(topic)
    if not info or info["text"] is None:
        return [build_topic_card()]
    return [TextMessage(text=topic_short_text(topic)),
            build_next_step_card(include_detail=True)]


def messages_for_concern(code: Optional[str]) -> List:
    return [TextMessage(text=concern_short_text(code)),
            build_next_step_card(include_detail=True)]
