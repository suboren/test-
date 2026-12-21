"""一輪一包回覆（Lin 2026-12-17：不要一直跑出訊息）。

原則：每位好友每輪只送一則訊息物件，送完停下來等好友回覆。
原本「文字 + 卡片 + 追問」的多物件清單在送出邊界合併：
- 純文字多則 → 合併成一則文字（空行分隔）。
- 文字 + Flex 卡 → 文字併入卡片 body（卡前文字放 body 開頭、
  卡後文字放 body 結尾，次要資訊都在同一張卡裡）。
- 多張 Flex 卡 → 合成一則 carousel（左右滑），不再連續跳出多張。
- 例外：標記 keep_separate 的卡（如健診問題卡）獨立一則、同輪送出，
  不與高卡合成等高 carousel，避免矮卡中間大片空白（Lin 2026-12-21）。
Quick Reply 保留（附在合併後唯一一則上），好友點選再進下一步。
"""
from __future__ import annotations

import copy
from typing import List, Optional

from linebot.v3.messaging import FlexContainer, FlexMessage, TextMessage

MAX_CAROUSEL_BUBBLES = 12
_TEXT_COMPONENT_LIMIT = 1800


def _text_components(text: str) -> List[dict]:
    """長文字切成多個 Flex text component（單一 component 上限 2000 字）。"""
    text = str(text or "").strip()
    if not text:
        return []
    chunks = [text[i:i + _TEXT_COMPONENT_LIMIT]
              for i in range(0, len(text), _TEXT_COMPONENT_LIMIT)]
    return [{"type": "text", "text": c, "wrap": True,
             "size": "sm", "color": "#2C3E50"} for c in chunks]


def _bubble_dict(message) -> Optional[dict]:
    contents = getattr(message, "contents", None)
    if contents is None:
        return None
    try:
        data = contents.to_dict()
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _embed_texts(bubble: dict, before: List[str], after: List[str]) -> dict:
    bubble = copy.deepcopy(bubble)
    body = bubble.get("body")
    if not isinstance(body, dict) or body.get("type") != "box":
        body = {"type": "box", "layout": "vertical", "spacing": "sm",
                "paddingAll": "14px", "contents": []}
        bubble["body"] = body
    contents = body.setdefault("contents", [])
    head: List[dict] = []
    for t in before:
        head += _text_components(t)
    tail: List[dict] = []
    for t in after:
        tail += _text_components(t)
    if head:
        contents[:0] = head + ([{"type": "separator", "margin": "md"}]
                               if contents else [])
    if tail:
        if contents:
            contents.append({"type": "separator", "margin": "md"})
        contents += tail
    return bubble


def _footer_into_body(bubble: dict) -> dict:
    """carousel 等高時 footer 釘底會在矮卡中間留空白：footer 內容
    移入 body 尾端，內容靠上緊湊排列。"""
    footer = bubble.pop("footer", None)
    if not isinstance(footer, dict):
        return bubble
    items = [c for c in footer.get("contents", []) if isinstance(c, dict)]
    if not items:
        return bubble
    body = bubble.get("body")
    if not isinstance(body, dict) or body.get("type") != "box":
        body = {"type": "box", "layout": "vertical", "spacing": "sm",
                "paddingAll": "14px", "contents": []}
        bubble["body"] = body
    contents = body.setdefault("contents", [])
    if contents:
        contents.append({"type": "separator", "margin": "md"})
    contents += items
    return bubble


def coalesce_messages(messages: List) -> List:
    msgs = [m for m in (messages or []) if m is not None]
    if any(getattr(m, "keep_separate", False) for m in msgs):
        out: List = []
        group: List = []
        for m in msgs:
            if getattr(m, "keep_separate", False):
                out += _coalesce_group(group)
                group = []
                out.append(m)
            else:
                group.append(m)
        out += _coalesce_group(group)
        return out
    return _coalesce_group(msgs)


def _coalesce_group(messages: List) -> List:
    """把一輪要送的訊息清單合併成恰好一則（空清單回空）。

    無法合併的型別（非文字/Flex）原樣回傳，避免弄丟內容；
    目前所有回覆路徑都是文字/Flex。
    """
    msgs = [m for m in (messages or []) if m is not None]
    if len(msgs) <= 1:
        return msgs
    quick_reply = None
    for m in msgs:
        if getattr(m, "quick_reply", None) is not None:
            quick_reply = m.quick_reply

    if all(isinstance(m, TextMessage) for m in msgs):
        merged = TextMessage(text="\n\n".join(
            m.text.strip() for m in msgs if m.text and m.text.strip()))
        if quick_reply is not None:
            merged.quick_reply = quick_reply
        return [merged]

    # 依序收集 bubble；文字併入相鄰卡片（前無卡先暫存，併入下一張開頭）
    bubbles: List[dict] = []
    alt_texts: List[str] = []
    pending_before: List[str] = []
    for m in msgs:
        if isinstance(m, TextMessage):
            if bubbles:
                bubbles[-1] = _embed_texts(bubbles[-1], [], [m.text])
            else:
                pending_before.append(m.text)
            continue
        data = _bubble_dict(m)
        if data is None:
            return msgs  # 未知型別不合併，避免遺失
        if getattr(m, "alt_text", ""):
            alt_texts.append(m.alt_text)
        if data.get("type") == "carousel":
            inner = [b for b in data.get("contents", [])
                     if isinstance(b, dict)]
            if not inner:
                return msgs
            if pending_before:
                inner[0] = _embed_texts(inner[0], pending_before, [])
                pending_before = []
            bubbles += inner
        elif data.get("type") == "bubble":
            bubbles.append(_embed_texts(data, pending_before, []))
            pending_before = []
        else:
            return msgs
    if pending_before:  # 沒有任何卡片可併（理論上不會走到）
        return [TextMessage(text="\n\n".join(pending_before))]
    if not bubbles:
        return msgs
    bubbles = bubbles[:MAX_CAROUSEL_BUBBLES]
    if len(bubbles) > 1:
        bubbles = [_footer_into_body(b) for b in bubbles]
    contents = (bubbles[0] if len(bubbles) == 1
                else {"type": "carousel", "contents": bubbles})
    merged = FlexMessage(
        alt_text=("／".join(alt_texts) or "Carol 回覆")[:400],
        contents=FlexContainer.from_dict(contents))
    if quick_reply is not None:
        merged.quick_reply = quick_reply
    return [merged]
