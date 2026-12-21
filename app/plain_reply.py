"""白話、分層回覆共用工具。

呈現原則（使用者回報字太多、看不懂後訂定）：
1. 圖卡先講結論，文字只補白話短句（每點一行）。
2. 第一則文字訊息有字數上限；原因/數據與詳細算式分層，
   點「看為什麼」/「看詳細說明」才展開。
3. 術語換白話，必要術語第一次出現加註解。
4. 段落去重複：同一句話不重複送。
"""
from __future__ import annotations

import re
import threading
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlencode

from linebot.v3.messaging import FlexContainer, FlexMessage

# 第一則文字訊息上限（圖卡之後的短說明）
FIRST_TEXT_LIMIT = 320
DETAIL_TTL_SECONDS = 30 * 60

# 術語 -> 白話（直接替換，不留術語）
JARGON_REPLACEMENTS: List[Tuple[str, str]] = [
    ("風險轉嫁", "出事時不用自己全付"),
    ("轉嫁給保險公司", "交給保險公司分擔"),
    ("轉嫁", "分擔"),
    ("基準下限", "至少要有"),
    ("基準上限", "比較安心的額度"),
    ("參考門檻", "大概需要的年預算"),
    ("門檻", "大概需要的額度"),
    ("買足核心保障的參考門檻", "大概需要的年預算"),
    ("預算充足度", "預算夠不夠"),
    ("預算判斷", "預算夠不夠"),
    ("配置", "這樣分錢"),
    ("缺口算式", "還差多少（算法）"),
    ("數據佐證", "數字依據"),
    ("機會成本", "省下來的錢可以怎麼用"),
    ("保障槓桿低", "花很多保費、保障卻不多"),
    ("保障槓桿", "小保費換大保障"),
    ("槓桿高", "小保費換大保障"),
    ("現金價值", "保單裡累積的錢"),
    ("核保", "保險公司審核能不能保"),
    ("等待期", "買了之後要等多久才開始賠"),
    ("除外責任", "不賠的情況"),
    ("既往症", "投保前就有的病"),
    ("一次金", "一次給一筆錢"),
    ("定額給付", "固定金額給付"),
    ("日額", "日額（住院一天給多少）"),
    ("實支限額", "住院自費收據最多賠多少"),
    ("實支實付", "實支實付（住院自費收據核銷）"),
    ("實支", "實支（住院自費收據核銷）"),
    ("雜費限額", "自費項目最多賠多少"),
    ("雜費", "自費項目"),
    ("冗餘", "重複買的"),
    ("瘦身候選", "可以先檢討的保單"),
    ("空窗期", "沒保障的空檔"),
    ("請求權時效", "申請期限"),
    ("家庭責任", "家人要靠這筆錢生活"),
    ("收入中斷", "沒辦法工作賺錢"),
    ("現金流", "每個月要花的錢"),
    ("費率", "保費價格"),
    ("保額佔比", "保障佔多少"),
    ("保費佔比", "保費佔多少"),
]

# 必要術語第一次出現時加白話註解（不替換，保留名詞方便對照保單）
TERM_NOTES: List[Tuple[str, str]] = [
    ("要保人豁免", "要保人豁免（繳費的人出事，保費不用再繳、保障繼續）"),
    ("減額繳清", "減額繳清（不用再繳費，但保障變少）"),
    ("解約金", "解約金（提前解約能拿回的錢）"),
    ("正本/副本", "正本/副本（收據原件或影本）"),
]

BANNED_JARGON = ("風險轉嫁", "基準下限", "基準上限", "參考門檻",
                 "機會成本", "數據佐證")


def plainify(text: str) -> str:
    """術語換白話 + 必要術語加註解（只註解第一次）。"""
    out = str(text or "").replace("實支實付", "\x00SHIZHI\x00")
    for term, plain in JARGON_REPLACEMENTS:
        out = out.replace(term, plain)
    # 替換後可能出現「住院自費收據核銷（住院自費收據核銷）」類重複，收斂
    out = re.sub(r"(實支(?:實付)?)（住院自費收據核銷）（住院自費收據核銷）", r"\1（住院自費收據核銷）", out)
    out = out.replace("住院日額（住院一天給多少）", "住院日額（住院一天給多少）")
    out = out.replace("\x00SHIZHI\x00", "實支實付（住院自費收據核銷）")
    out = out.replace("自然保費價格", "保費會")
    out = re.sub(r"買了之後要等多久才開始賠\s*(\d+)\s*日", r"要等 \1 天才開始賠", out)
    out = re.sub(r"買了之後要等多久才開始賠\s*(\d+)\s*天", r"要等 \1 天才開始賠", out)
    for term, noted in TERM_NOTES:
        if term in out and noted not in out:
            out = out.replace(term, noted, 1)
    return out


def dedupe_lines(text: str) -> str:
    """段落/行去重複（忽略空白與標點差異），保留第一次出現。"""
    seen = set()
    kept: List[str] = []
    for line in str(text or "").splitlines():
        key = re.sub(r"[\s，。、；：:・•\-—（）()【】\[\]]", "", line)
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        kept.append(line.rstrip())
    # 收斂連續空行
    out: List[str] = []
    for line in kept:
        if line == "" and out and out[-1] == "":
            continue
        out.append(line)
    return "\n".join(out).strip()


def short_text(text: str, limit: int = FIRST_TEXT_LIMIT,
               max_lines: int = 6) -> str:
    """白話化 + 去重複 + 截到第一則文字上限（以行截斷，不切半句）。"""
    cleaned = dedupe_lines(plainify(text))
    lines = [ln for ln in cleaned.splitlines() if ln.strip()]
    picked: List[str] = []
    total = 0
    for line in lines:
        add = len(line) + (1 if picked else 0)
        if picked and (total + add > limit or len(picked) >= max_lines):
            break
        if not picked and len(line) > limit:
            picked.append(line[:limit].rstrip() + "…")
            total = limit
            break
        picked.append(line)
        total += add
    # 截斷時保留最後的分層提示行（看為什麼/看詳細說明）
    if lines and len(picked) < len(lines):
        hint = lines[-1]
        if ("看詳細說明" in hint or "看為什麼" in hint) and hint not in picked:
            if picked and sum(len(x) + 1 for x in picked) + len(hint) > limit:
                picked = picked[:-1]
            picked.append(hint)
    return "\n".join(picked)


def money_wan(amount: float) -> str:
    """數字口語化：萬元為主，小額用元。"""
    amount = float(amount or 0)
    if abs(amount) >= 10_000:
        wan = amount / 10_000
        text = f"{wan:,.0f}" if wan == int(wan) else f"{wan:,.1f}"
        return f"{text} 萬"
    return f"{amount:,.0f} 元"


def status_light(ratio: float) -> Tuple[str, str, str]:
    """紅黃綠狀態燈：回傳 (emoji, 白話標籤, 顏色)。ratio=現有/至少要有。"""
    if ratio >= 1.0:
        return "🟢", "夠了", "#1E8449"
    if ratio >= 0.6:
        return "🟡", "差一點", "#B7950B"
    return "🔴", "不夠", "#C0392B"


CATEGORY_ICONS = {
    "medical": "🏥", "醫療險": "🏥", "醫療": "🏥",
    "cancer": "🎗️", "癌症 / 重大傷病": "🎗️", "癌症": "🎗️",
    "accident": "⚠️", "意外險": "⚠️", "意外": "⚠️",
    "life": "👨‍👩‍👧", "壽險 / 儲蓄": "👨‍👩‍👧", "壽險": "👨‍👩‍👧",
    "disability": "🦽", "失能/長照": "🦽",
    "surgery": "🔪", "手術": "🔪",
    "usd_life": "💵", "其他 / 附約": "📄",
}


def category_icon(code_or_label: str) -> str:
    return CATEGORY_ICONS.get(code_or_label, "🛡️")


# ---------------------------------------------------------------- 詳細說明分層
class DetailStore:
    """第二/三層內容暫存（記憶體、TTL 30 分鐘，不寫 DB）。

    kind 區分功能（planning/checkup/preclaim/education/premium/...），
    每位用戶每種功能只留最新一份。
    """

    def __init__(self, ttl_seconds: int = DETAIL_TTL_SECONDS):
        self.ttl = ttl_seconds
        self._data: Dict[Tuple[str, str], Tuple[str, str, str, float]] = {}
        self._last: Dict[str, str] = {}
        self._lock = threading.Lock()

    def save(self, user_key: str, kind: str, title: str,
             reason: str = "", detail: str = "") -> None:
        with self._lock:
            self._data[(user_key, kind)] = (
                title, plainify(dedupe_lines(reason)),
                plainify(dedupe_lines(detail)), time.time() + self.ttl)
            self._last[user_key] = kind

    def get(self, user_key: str, kind: str) -> Optional[Tuple[str, str, str]]:
        with self._lock:
            hit = self._data.get((user_key, kind))
            if not hit or hit[3] <= time.time():
                self._data.pop((user_key, kind), None)
                return None
            return hit[0], hit[1], hit[2]

    def last_kind(self, user_key: str) -> Optional[str]:
        with self._lock:
            return self._last.get(user_key)

    def clear_kind(self, user_key: str, kind: str) -> None:
        """只清除某一種功能的暫存（例如 checkup），其他功能保留。"""
        with self._lock:
            self._data.pop((user_key, kind), None)
            if self._last.get(user_key) == kind:
                self._last.pop(user_key, None)

    def clear_user(self, user_key: str) -> None:
        with self._lock:
            for key in [k for k in self._data if k[0] == user_key]:
                self._data.pop(key, None)
            self._last.pop(user_key, None)


details = DetailStore()


def _text(t: str, **kw) -> dict:
    node = {"type": "text", "text": str(t)[:2000], "wrap": True}
    node.update(kw)
    return node


def detail_buttons(kind: str, has_reason: bool = True,
                   has_detail: bool = True) -> List[dict]:
    """分層按鈕：看為什麼（原因/數字依據）、看詳細說明（算式/條款）。"""
    buttons: List[dict] = []
    if has_reason:
        buttons.append({
            "type": "button", "style": "secondary", "height": "sm",
            "action": {"type": "postback", "label": "🤔 看為什麼",
                       "data": urlencode({"action": "show_detail",
                                          "kind": kind, "layer": "reason"}),
                       "displayText": "看為什麼"}})
    if has_detail:
        buttons.append({
            "type": "button", "style": "secondary", "height": "sm",
            "action": {"type": "postback", "label": "📖 看詳細說明",
                       "data": urlencode({"action": "show_detail",
                                          "kind": kind, "layer": "detail"}),
                       "displayText": "看詳細說明"}})
    return buttons


def build_detail_card(kind: str, title: str, has_reason: bool = True,
                      has_detail: bool = True) -> FlexMessage:
    """第一層之後的分層入口卡（結論已在圖卡，這裡只給展開按鈕）。"""
    return FlexMessage(
        alt_text=f"{title}：看為什麼／看詳細說明"[:400],
        contents=FlexContainer.from_dict({
            "type": "bubble", "size": "mega",
            "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                     "paddingAll": "14px", "contents": [
                         _text("想多了解一點嗎？", weight="bold", size="sm",
                               color="#1B4F72"),
                         _text("上面是結論。點下面看原因和數字，"
                               "或看完整算法。", size="xs", color="#5D6D7E"),
                     ]},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                       "paddingAll": "12px",
                       "contents": detail_buttons(kind, has_reason, has_detail)},
        }))
