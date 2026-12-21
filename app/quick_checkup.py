"""快速健診（免填個資、預設不持久保存）— 規格 §7.3。

- 不問姓名、身分證字號、電話、地址、生日、保單號；只問四類保障「大約多少」。
- 選項是金額區間（不收精確數字），「不確定」標示待確認，不判定為沒有保障。
- 答案只放在記憶體短期 Session（閒置 30 分鐘、最長 2 小時）；
  產生結果後立即清除；不寫 DB、不寫試算表、不送 AI、不記 log。
- 不需要隱私同意或綁定（沒有持久化、沒有送第三方），但須一對一私訊，
  避免在群組顯示個人保障內容。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from linebot.v3.messaging import FlexContainer, FlexMessage

from app.checkup_benchmarks import (
    ACCIDENT_BENCHMARK, CANCER_BENCHMARK, MEDICAL_BENCHMARK,
)

IDLE_TTL_SECONDS = 30 * 60
MAX_TTL_SECONDS = 2 * 60 * 60

LIFE_BENCHMARK = (3_000_000, 5_000_000)  # 與 checkup_benchmarks.rank_problems 同口徑

# (欄位代碼, 題目, 一般參考區間)
FIELDS: List[Tuple[str, str, Tuple[int, int]]] = [
    ("med", "醫療實支（住院雜費、自費收據）", MEDICAL_BENCHMARK),
    ("cancer", "癌症／重大傷病一次金", CANCER_BENCHMARK),
    ("accident", "意外身故／失能", ACCIDENT_BENCHMARK),
    ("life", "壽險（身故保障）", LIFE_BENCHMARK),
]
FIELD_CODES = tuple(code for code, _q, _b in FIELDS)
TIERS = ("none", "below", "mid", "ok", "unknown")
_BENCH = {code: bench for code, _q, bench in FIELDS}

DISCLAIMER = (
    "本結果依你選的大約區間與一般參考值整理，只是參考，不是投保建議，"
    "也不保證理賠；實際保障以保單條款與保險公司審核為準。"
)
PRIVACY_NOTE = (
    "不必填姓名或身分證字號，我們只用健診需要的保障區間。"
    "結果顯示後本次答案就從系統暫存清除，沒有選擇儲存的資料不會留下；"
    "LINE 聊天紀錄本身由 LINE 保存，Carol 無法刪除。"
)


def _wan(value: int) -> str:
    return f"{value / 10000:.0f}萬"


def short_title(code: str) -> str:
    return dict((c, q) for c, q, _b in FIELDS)[code].split("（")[0]


def tier_options(code: str) -> List[Tuple[str, str]]:
    """欄位的選項：(tier, 顯示文字)。區間由參考基準自動生成。"""
    low, high = _BENCH[code]
    return [
        ("none", "沒有"),
        ("below", f"未滿{_wan(low)}"),
        ("mid", f"{_wan(low)}～{_wan(high)}"),
        ("ok", f"{_wan(high)}以上"),
        ("unknown", "不確定"),
    ]


def verdict_text(code: str, tier: str) -> str:
    low, high = _BENCH[code]
    if tier == "none":
        return "沒有這項保障，是缺口"
    if tier == "below":
        return f"低於一般參考下限 {_wan(low)}，明顯不足"
    if tier == "mid":
        return f"在 {_wan(low)}～{_wan(high)} 之間，只達下限"
    if tier == "ok":
        return f"達 {_wan(high)} 以上，相對充足"
    return "未提供／待確認，不判定為沒有保障"


_SEVERITY = {"none": 3, "below": 2, "mid": 1}


def gaps(answers: Dict[str, str]) -> List[str]:
    """依嚴重度排序的缺口標籤（不確定的不列入）。"""
    ranked = sorted(
        ((code, tier) for code, tier in answers.items() if tier in _SEVERITY),
        key=lambda item: (-_SEVERITY[item[1]], FIELD_CODES.index(item[0])),
    )
    return [short_title(code) for code, _tier in ranked]


@dataclass
class QuickSession:
    answers: Dict[str, str] = field(default_factory=dict)
    revision: int = 0
    created_at: float = field(default_factory=time.time)
    touched_at: float = field(default_factory=time.time)

    def copy(self) -> "QuickSession":
        return QuickSession(dict(self.answers), self.revision,
                            self.created_at, self.touched_at)


class QuickCheckupStore:
    """每位使用者一份記憶體暫存；逾時自動作廢。"""

    def __init__(self, idle_ttl: int = IDLE_TTL_SECONDS, max_ttl: int = MAX_TTL_SECONDS):
        self.idle_ttl = idle_ttl
        self.max_ttl = max_ttl
        self._data: Dict[str, QuickSession] = {}
        self._lock = threading.Lock()

    def _expired(self, s: QuickSession, now: float) -> bool:
        return now - s.touched_at > self.idle_ttl or now - s.created_at > self.max_ttl

    def _prune(self, now: float) -> None:
        for key in [k for k, s in self._data.items() if self._expired(s, now)]:
            del self._data[key]

    def start(self, user_key: str) -> QuickSession:
        with self._lock:
            self._prune(time.time())
            self._data[user_key] = QuickSession()
            return self._data[user_key].copy()

    def get(self, user_key: str) -> Optional[QuickSession]:
        with self._lock:
            self._prune(time.time())
            s = self._data.get(user_key)
            return s.copy() if s else None

    def answer(self, user_key: str, code: str, tier: str,
               revision: int) -> Tuple[Optional[QuickSession], Optional[str]]:
        """CAS 寫入：revision 不符（舊按鈕）或 session 不存在都拒絕。"""
        if code not in FIELD_CODES or tier not in TIERS:
            return None, "invalid"
        with self._lock:
            now = time.time()
            self._prune(now)
            s = self._data.get(user_key)
            if s is None:
                return None, "expired"
            if s.revision != revision:
                return None, "stale"
            s.answers[code] = tier
            s.revision += 1
            s.touched_at = now
            return s.copy(), None

    def clear(self, user_key: str) -> bool:
        with self._lock:
            return self._data.pop(user_key, None) is not None


store = QuickCheckupStore()


def next_field(answers: Dict[str, str]) -> Optional[Tuple[int, str, str]]:
    for index, (code, question, _b) in enumerate(FIELDS):
        if code not in answers:
            return index, code, question
    return None


# ---------------------------------------------------------------- Flex
def _text(t: str, **kw) -> dict:
    node = {"type": "text", "text": str(t)[:2000], "wrap": True}
    node.update(kw)
    return node


def _button(label: str, data: str, display: str, primary: bool = False) -> dict:
    node = {"type": "button", "height": "sm",
            "style": "primary" if primary else "secondary",
            "action": {"type": "postback", "label": label[:20],
                       "data": data, "displayText": display[:300]}}
    if primary:
        node["color"] = "#2E7D5B"
    return node


def _flex(alt: str, bubble: dict) -> FlexMessage:
    return FlexMessage(alt_text=alt[:400], contents=FlexContainer.from_dict(bubble))


def build_entry_card() -> FlexMessage:
    """保單健診入口：快速健診（預設）／使用我的保單健診（選用）。"""
    bubble = {
        "type": "bubble", "size": "mega",
        "body": {"type": "box", "layout": "vertical", "spacing": "md",
                 "paddingAll": "16px", "contents": [
                     _text("保單健診", weight="bold", size="lg", color="#1B4F72"),
                     _text("快速健診不用填個資，回答四題保障大約多少，"
                           "馬上看缺口；已在 Carol 建檔的保單，可以選第二個。",
                           size="sm", color="#34495E"),
                     _text(PRIVACY_NOTE, size="xs", color="#7F8C8D"),
                 ]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": [
                       _button("快速健診（免填個資）", "act=checkup_quick",
                               "快速健診", primary=True),
                       _button("使用我的保單健診", "act=checkup_saved",
                               "使用我的保單健診"),
                       _button("個資管理", "act=privacy_manage", "個資管理"),
                   ]},
    }
    return _flex("保單健診：快速健診（免填個資）或使用我的保單", bubble)


def build_question_card(session: QuickSession) -> FlexMessage:
    nxt = next_field(session.answers)
    if nxt is None:
        raise ValueError("all answered")
    index, code, question = nxt
    buttons = [
        _button(label, f"act=qc_set&f={code}&v={tier}&rev={session.revision}",
                f"{short_title(code)}：{label}")
        for tier, label in tier_options(code)
    ]
    buttons.append(_button("取消並清除本次資料", "act=privacy_clear_temp",
                           "清除本次資料"))
    bubble = {
        "type": "bubble", "size": "mega",
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": [
                     _text(f"快速健診 {index + 1}/{len(FIELDS)}", size="xs",
                           color="#7F8C8D"),
                     _text(f"你的「{question}」保額大約多少？", weight="bold",
                           size="md", color="#1B4F72"),
                     _text("所有保單加起來的大約金額就好；不知道就選「不確定」。",
                           size="xs", color="#7F8C8D"),
                 ]},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": buttons},
    }
    return _flex(f"快速健診 {index + 1}/{len(FIELDS)}：{question}", bubble)


def build_result_card(answers: Dict[str, str]) -> FlexMessage:
    lines = [_text(f"• {short_title(code)}：{verdict_text(code, answers.get(code, 'unknown'))}",
                   size="sm", color="#2C3E50")
             for code in FIELD_CODES]
    ranked = gaps(answers)
    summary = ("優先補強順序：" + "、".join(ranked)) if ranked else \
        "依你選的區間，沒有看到明顯缺口。"
    unknown = [short_title(c) for c in FIELD_CODES
               if answers.get(c, "unknown") == "unknown"]
    body = [_text("快速健診結果", weight="bold", size="lg", color="#1B4F72"),
            _text(summary, weight="bold", size="sm",
                  color="#B03A2E" if ranked else "#117864"),
            *lines]
    if unknown:
        body.append(_text("待確認：" + "、".join(unknown) +
                          "。可以翻保單或找顧問確認後再健診一次。",
                          size="xs", color="#7F8C8D"))
    body.append(_text(DISCLAIMER, size="xs", color="#7F8C8D", margin="md"))
    body.append(_text("本次答案已從暫存清除，沒有存進你的保單資料。",
                      size="xs", color="#7F8C8D"))
    bubble = {
        "type": "bubble", "size": "mega",
        "body": {"type": "box", "layout": "vertical", "spacing": "sm",
                 "paddingAll": "16px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm",
                   "paddingAll": "12px", "contents": [
                       _button("重新健診", "act=checkup_quick", "重新健診", primary=True),
                       _button("找顧問", "act=menu_advisor", "找顧問"),
                       _button("個資管理", "act=privacy_manage", "個資管理"),
                   ]},
    }
    return _flex("快速健診結果：" + summary, bubble)
