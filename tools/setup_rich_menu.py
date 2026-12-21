#!/usr/bin/env python3
"""建立 LINE Rich Menu V2.1（單頁六宮格）並安全設為全體預設。

規格：LINE_BOT_RICH_MENU_V2.1_DEVELOPMENT_SPEC.md 第 2、5、10 節。
六格（3 欄 x 2 列，2500x1686，欄寬 833/833/834、列高 843/843）：
    保單健診 act=menu_checkup    | 理賠試算 act=menu_claim_calc | 商品比較 act=menu_product_cmp
    我的保單 act=menu_my_policies | 理賠指南 act=menu_claim_guide | 找顧問   act=menu_advisor
點選送 postback（displayText=label），不經 LLM 判斷。

選單定義來源：優先以 importlib 載入 app/menu_registry.py 的 MENUS /
build_rich_menu_payload()；檔案不存在、載入失敗或內容與 V2.1 規格不一致時，
改用本檔內建的同值常數 fallback，因此在 Cloud Shell 單獨執行本檔也可運作。

Token 取得（不要把 token 寫進程式、聊天或 log）：
    方法 A（環境變數）：
        export LINE_CHANNEL_ACCESS_TOKEN=...   # 從 Secret Manager 讀出後注入
        python3 tools/setup_rich_menu.py
    方法 B（Cloud Shell 直接讀 Secret Manager，不印出值）：
        python3 tools/setup_rich_menu.py --from-secret-manager
        # 內部執行 gcloud secrets versions access latest
        #   --secret=LINE_CHANNEL_ACCESS_TOKEN --project=sinuous-land-517402-v0

其他選項：
    --dry-run        只產生 tools/rich_menu_v21.png + .json，印 payload 與
                     規格檢查（尺寸/大小/bounds 並集），不呼叫 LINE API
    --image PATH     圖片輸出路徑（預設 tools/rich_menu_v21.png）
    --json PATH      payload JSON 輸出路徑（預設 tools/rich_menu_v21.json）
    --replace        （僅供 setup() 函式庫流程）成功後刪除其他同名舊選單；
                     分段發布（預設指令）不刪任何選單。
                     永遠不刪除部署前的舊 default ID（回滾用），即使同名。
    --project ID     Secret Manager 專案（預設 sinuous-land-517402-v0）

分段發布（規格 10.1，指令列預設只做到候選，不切全體預設）：
    1) 候選：python3 tools/setup_rich_menu.py --from-secret-manager \
             [--test-user-id U...]
       記錄舊 default -> validate -> create -> 上傳圖片 -> （可選）只掛到
       獲准測試帳號 -> 寫 tools/rich_menu_release.json。不會改全體預設。
    2) 測試帳號實機點六格、舊按鈕、健診、個資管理。
    3) 正式切換（需人工批准）：
       APPROVE_PRODUCTION_RELEASE=YES python3 tools/setup_rich_menu.py \
             --from-secret-manager --promote <新 richMenuId>
    4) 回滾（需人工批准）：
       APPROVE_PRODUCTION_RELEASE=YES python3 tools/setup_rich_menu.py \
             --from-secret-manager --rollback <舊 richMenuId 或 none>

setup()（函式庫用，一次做完到設預設）的流程：
    GET 舊 default ID（404/無預設容忍並記錄）
    -> POST /v2/bot/richmenu/validate（成功才 create）
    -> POST /v2/bot/richmenu 建立 -> 上傳圖片 -> 設為全體預設
    -> GET 驗證新 default ID -> 印舊/新 ID 與回滾指令。
回滾：POST /v2/bot/user/all/richmenu/{OLD_ID}（舊選單預設保留不刪除）。
"""
import argparse
import copy
import importlib.util
import io
import json
import os
import struct
import subprocess
import sys
import urllib.error
import urllib.request

WIDTH, HEIGHT = 2500, 1686
COL_WIDTHS = [833, 833, 834]   # 合計 2500
ROW_HEIGHTS = [843, 843]       # 合計 1686
COLS, ROWS = 3, 2
MENU_NAME = "main-richmenu-v2.1"
CHAT_BAR_TEXT = "功能選單"
API_BASE = "https://api.line.me"
DATA_API_BASE = "https://api-data.line.me"
MAX_IMAGE_BYTES = 900 * 1024   # 規格建議 ≤900KB（LINE 上限 1MB）

# 內建 fallback 常數（與 app/menu_registry.py 應同值；規格第 2 節）。
# icon: ecg 心電 / calculator 計算機 / compare 並排卡 / folder 文件夾 /
#       guide 指南文件 / chat 對話框
BUILTIN_MENUS = [
    {"label": "保單健診", "subtitle": "保障缺口一次看",
     "action": "menu_checkup", "color": "#DFECE2", "icon": "ecg"},
    {"label": "理賠試算", "subtitle": "預估可理賠金額",
     "action": "menu_claim_calc", "color": "#DCE9F5", "icon": "calculator"},
    {"label": "商品比較", "subtitle": "自選兩款並排比較",
     "action": "menu_product_cmp", "color": "#E9E3F5", "icon": "compare"},
    {"label": "我的保單", "subtitle": "查詢明細・更新資料",
     "action": "menu_my_policies", "color": "#F6ECD5", "icon": "folder"},
    {"label": "理賠指南", "subtitle": "申請流程・文件清單",
     "action": "menu_claim_guide", "color": "#F6E5D8", "icon": "guide"},
    {"label": "找顧問", "subtitle": "真人專業協助",
     "action": "menu_advisor", "color": "#F3DFE7", "icon": "chat"},
]
MENUS = BUILTIN_MENUS  # 對外常數（fallback 值；實際取用走 get_menus()）

# 設計：奶油底 + 粉彩圓角卡片 + 簡筆圖示 + 粉圓圓體字（缺字 fallback Noto CJK）
BG_COLOR = "#FFF6EA"
TITLE_COLOR = "#33291F"      # 深色字，高對比
SUBTITLE_COLOR = "#5A4A3A"   # 深色副標（粉彩底上仍高對比）
# (圖示圓底色, 圖示線色)，與各格卡片底色同色系
ICON_STYLES = [
    ("#B9D8C2", "#2E6B45"),  # 保單健診 綠
    ("#B7CFE8", "#2F5D8A"),  # 理賠試算 藍
    ("#CFC2E8", "#5B4A8A"),  # 商品比較 紫
    ("#EBD9A8", "#8A6414"),  # 我的保單 黃
    ("#EBC7AC", "#9A5426"),  # 理賠指南 橘
    ("#E3B7C9", "#8F3A5E"),  # 找顧問 粉
]

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_HERE)
# (路徑, TTC face index)；Noto CJK TTC 的 TC face 為 index 3
FONT_CANDIDATES = [
    (os.path.join(_HERE, "fonts", "jf-openhuninn-subset.ttf"), 0),  # jf open 粉圓（OFL）
    (os.path.join(_HERE, "fonts", "jf-openhuninn-2.1.ttf"), 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 3),
    ("/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc", 3),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 3),
    ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc", 3),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/System/Library/Fonts/PingFang.ttc", 0),
]

REGISTRY_SOURCE = "builtin fallback（尚未載入）"
LAST_DEPLOYMENT = {}  # setup() 後記錄 {"old_id": ..., "new_id": ...}
_menus_cache = None
_font_cache = None
_registry_cache = None  # (module, reason)


# --------------------------------------------------------------------------
# Menu Registry 載入（app/menu_registry.py 優先，內建常數 fallback）
# --------------------------------------------------------------------------
def _load_registry_module():
    """以 importlib 載入 app/menu_registry.py；不存在/失敗回 None。"""
    global _registry_cache
    if _registry_cache is not None:
        return _registry_cache
    path = os.path.join(_REPO_ROOT, "app", "menu_registry.py")
    if not os.path.exists(path):
        _registry_cache = (None, "app/menu_registry.py 不存在")
        return _registry_cache
    try:
        if _REPO_ROOT not in sys.path:
            sys.path.insert(0, _REPO_ROOT)  # 讓 registry 的 app.* import 可用
        spec = importlib.util.spec_from_file_location("_carol_menu_registry", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _registry_cache = (module, "")
    except Exception as exc:  # 載入失敗不阻擋工具：fallback 內建常數
        _registry_cache = (None, f"app/menu_registry.py 載入失敗（{type(exc).__name__}: {exc}）")
    return _registry_cache


def _field(item, *names):
    for name in names:
        value = item.get(name) if isinstance(item, dict) else getattr(item, name, None)
        if value:
            return value
    return None


def _normalize_action(raw) -> str:
    """'act=menu_checkup' / 'menu_checkup' -> 'menu_checkup'。"""
    text = str(raw or "").strip()
    if "=" in text:
        for pair in text.split("&"):
            key, _, value = pair.partition("=")
            if key in ("act", "action") and value:
                return value
    return text


def _extract_menus(module):
    """把 registry 的 MENUS 正規化成內建格式；與 V2.1 規格不一致回 None。"""
    raw = getattr(module, "MENUS", None)
    if raw is None:
        return None
    if isinstance(raw, dict):
        items = list(raw.values())
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        return None
    if len(items) != len(BUILTIN_MENUS):
        return None
    slot_order = {"top_left": 0, "top_middle": 1, "top_right": 2,
                  "bottom_left": 3, "bottom_middle": 4, "bottom_right": 5}
    def _sort_key(item):
        slot = _field(item, "slot") if not isinstance(item, (list, tuple)) else None
        order = _field(item, "order", "index") if not isinstance(item, (list, tuple)) else None
        if slot in slot_order:
            return slot_order[slot]
        return order if isinstance(order, int) else 99
    if all(_sort_key(item) != 99 for item in items):
        items = sorted(items, key=_sort_key)
    menus = []
    for i, item in enumerate(items):
        if isinstance(item, (list, tuple)):  # (label, subtitle, action, ...)
            label = item[0] if len(item) > 0 else None
            subtitle = item[1] if len(item) > 1 else None
            action = item[2] if len(item) > 2 else None
            color = item[3] if len(item) > 3 else None
            icon = item[4] if len(item) > 4 else None
        else:
            label = _field(item, "label", "title")
            subtitle = _field(item, "subtitle", "sub", "description")
            action = _field(item, "action", "act", "postback_data", "data")
            color = _field(item, "color", "bg", "background", "card_color")
            icon = _field(item, "icon", "icon_kind")
        menus.append({
            "label": label,
            "subtitle": subtitle,
            "action": _normalize_action(action),
            "color": color if isinstance(color, str) and color.startswith("#")
                     else BUILTIN_MENUS[i]["color"],
            # 圖示依 V2.1 工具規格固定繪製（心電/計算機/並排卡/文件夾/
            # 指南文件/對話框），不採用 registry 的 icon 命名。
            "icon": BUILTIN_MENUS[i]["icon"],
        })
    # 與規格逐格比對：label/subtitle/action 必須同值，否則整組 fallback，
    # 避免 registry 半成品讓圖片與 payload 與規格不一致。
    for got, want in zip(menus, BUILTIN_MENUS):
        if (got["label"], got["subtitle"], got["action"]) != \
                (want["label"], want["subtitle"], want["action"]):
            return None
    return menus


def get_menus() -> list:
    """六格定義：registry MENUS（驗證同值）優先，否則內建 fallback。"""
    global _menus_cache, REGISTRY_SOURCE
    if _menus_cache is not None:
        return copy.deepcopy(_menus_cache)
    module, reason = _load_registry_module()
    if module is not None:
        menus = _extract_menus(module)
        if menus is not None:
            REGISTRY_SOURCE = "app/menu_registry.py 的 MENUS"
            _menus_cache = menus
            return copy.deepcopy(menus)
        reason = "app/menu_registry.py 的 MENUS 與 V2.1 規格不一致或缺漏"
    REGISTRY_SOURCE = f"builtin fallback（{reason}）"
    _menus_cache = copy.deepcopy(BUILTIN_MENUS)
    return copy.deepcopy(_menus_cache)


def cell_bounds(index: int) -> dict:
    """第 index 格（左到右、上到下）的 bounds；欄 833/833/834、列 843/843，
    全覆蓋畫布、零重疊（規格第 5 節）。"""
    col, row = index % COLS, index // COLS
    return {
        "x": sum(COL_WIDTHS[:col]),
        "y": sum(ROW_HEIGHTS[:row]),
        "width": COL_WIDTHS[col],
        "height": ROW_HEIGHTS[row],
    }


def _builtin_payload(menus: list) -> dict:
    return {
        "size": {"width": WIDTH, "height": HEIGHT},
        "selected": True,
        "name": MENU_NAME,
        "chatBarText": CHAT_BAR_TEXT,
        "areas": [
            {
                "bounds": cell_bounds(i),
                "action": {
                    "type": "postback",
                    "label": menu["label"],
                    "data": f"act={menu['action']}",
                    "displayText": menu["label"],
                },
            }
            for i, menu in enumerate(menus)
        ],
    }


def build_rich_menu_payload() -> dict:
    """LINE create rich menu 的 JSON payload（規格第 5 節）。

    registry 若提供 build_rich_menu_payload() 且結果與規格完全一致，採用之；
    否則由 get_menus() 產生（確保圖片文案與 payload 同源）。
    """
    menus = get_menus()
    expected = _builtin_payload(menus)
    module, _reason = _load_registry_module()
    builder = getattr(module, "build_rich_menu_payload", None) if module else None
    if callable(builder):
        try:
            payload = builder()
        except Exception:
            payload = None
        if payload == expected:
            return copy.deepcopy(payload)
    return expected


# --------------------------------------------------------------------------
# 字型：粉圓優先，先驗證 glyph，缺字 fallback 系統 Noto CJK 並回報
# --------------------------------------------------------------------------
def _missing_chars(path: str, index: int, text: str) -> list:
    """回傳字型缺 glyph 的字元清單（去重、依出現順序）。"""
    chars = list(dict.fromkeys(c for c in text if not c.isspace()))
    try:
        from fontTools.ttLib import TTCollection, TTFont
        if path.lower().endswith(".ttc"):
            font = TTCollection(path).fonts[index]
        else:
            font = TTFont(path)
        cmap = font.getBestCmap()
        return [c for c in chars if ord(c) not in cmap]
    except Exception:
        pass
    # 無 fontTools 時用 Pillow mask 比對 .notdef（缺字 mask 為空或等同 notdef）
    from PIL import ImageFont
    font = ImageFont.truetype(path, 60, index=index)
    notdef = font.getmask("\ue000")
    notdef_key = (notdef.size, bytes(notdef))
    missing = []
    for c in chars:
        mask = font.getmask(c)
        if mask.size[1] == 0 or (mask.size, bytes(mask)) == notdef_key:
            missing.append(c)
    return missing


def font_selection() -> dict:
    """選字型並回報：{path, index, missing_in_huninn, fallback}。

    粉圓子集若缺新字，整張圖改用系統 Noto CJK（避免混字型），並記錄缺字。
    """
    global _font_cache
    if _font_cache is not None:
        return dict(_font_cache)
    text = "".join(m["label"] + m["subtitle"] for m in get_menus())
    huninn_missing = None
    chosen = None
    for path, index in FONT_CANDIDATES:
        if not os.path.exists(path):
            continue
        try:
            missing = _missing_chars(path, index, text)
        except Exception:
            continue
        if huninn_missing is None and "huninn" in os.path.basename(path):
            huninn_missing = missing
        if not missing:
            chosen = (path, index)
            break
        if chosen is None:
            chosen = (path, index)  # 先記第一個可用者，全缺時仍用它並警告
    if chosen is None:
        raise RuntimeError("找不到可用字型（粉圓子集與系統 Noto CJK 皆不存在）")
    path, index = chosen
    _font_cache = {
        "path": path,
        "index": index,
        "missing_in_huninn": huninn_missing or [],
        "fallback": "huninn" not in os.path.basename(path),
    }
    return dict(_font_cache)


def _load_font(size: int):
    from PIL import ImageFont
    sel = font_selection()
    return ImageFont.truetype(sel["path"], size, index=sel["index"])


def _fit_font(draw, text: str, size: int, max_width: float, min_size: int = 40):
    """字寬超過可用寬度時逐步縮小，確保不截斷。"""
    while size > min_size:
        font = _load_font(size)
        box = draw.textbbox((0, 0), text, font=font)
        if box[2] - box[0] <= max_width:
            return font
        size -= 4
    return _load_font(min_size)


# --------------------------------------------------------------------------
# 底圖：奶油底 + 粉彩圓角卡 + 簡筆圖示（2500x1686）
# --------------------------------------------------------------------------
def _draw_icon(draw, kind: str, cx: float, cy: float, r: float, color: str) -> None:
    """簡筆圖示：心電/計算機/並排卡/文件夾/指南文件/對話框。"""
    w = max(10, int(r * 0.16))
    if kind == "ecg":  # 心電圖
        pts = [(cx - r * 0.75, cy), (cx - r * 0.35, cy), (cx - r * 0.15, cy - r * 0.55),
               (cx + r * 0.15, cy + r * 0.55), (cx + r * 0.35, cy), (cx + r * 0.75, cy)]
        draw.line(pts, fill=color, width=w, joint="curve")
    elif kind == "calculator":  # 計算機：外框 + 顯示幕 + 按鍵點
        x0, y0, x1, y1 = cx - r * 0.55, cy - r * 0.8, cx + r * 0.55, cy + r * 0.8
        draw.rounded_rectangle([x0, y0, x1, y1], radius=r * 0.18, outline=color, width=w)
        draw.line([(x0 + r * 0.2, cy - r * 0.38), (x1 - r * 0.2, cy - r * 0.38)],
                  fill=color, width=w)
        for dx in (-0.28, 0.0, 0.28):
            for dy in (-0.05, 0.28, 0.58):
                draw.ellipse([cx + r * dx - r * 0.07, cy + r * dy - r * 0.07,
                              cx + r * dx + r * 0.07, cy + r * dy + r * 0.07], fill=color)
    elif kind == "compare":  # 並排兩張卡 + 中間對比點
        for x0, x1 in ((cx - r * 0.88, cx - r * 0.14), (cx + r * 0.14, cx + r * 0.88)):
            draw.rounded_rectangle([x0, cy - r * 0.72, x1, cy + r * 0.72],
                                   radius=r * 0.16, outline=color, width=w)
            for frac in (-0.32, 0.02, 0.36):
                draw.line([(x0 + r * 0.16, cy + r * frac), (x1 - r * 0.16, cy + r * frac)],
                          fill=color, width=w)
        draw.ellipse([cx - r * 0.09, cy - r * 0.09, cx + r * 0.09, cy + r * 0.09],
                     fill=color)
    elif kind == "folder":  # 文件夾：標籤 + 本體
        x0, x1 = cx - r * 0.85, cx + r * 0.85
        draw.line([(x0, cy + r * 0.68), (x0, cy - r * 0.55), (cx - r * 0.25, cy - r * 0.55),
                   (cx - r * 0.05, cy - r * 0.3), (x1, cy - r * 0.3), (x1, cy + r * 0.68),
                   (x0, cy + r * 0.68)], fill=color, width=w, joint="curve")
        draw.line([(x0 + r * 0.22, cy + r * 0.12), (x1 - r * 0.22, cy + r * 0.12)],
                  fill=color, width=w)
        draw.line([(x0 + r * 0.22, cy + r * 0.42), (cx + r * 0.3, cy + r * 0.42)],
                  fill=color, width=w)
    elif kind == "guide":  # 指南文件：折角文件 + 書籤
        x0, y0, x1, y1 = cx - r * 0.55, cy - r * 0.82, cx + r * 0.55, cy + r * 0.82
        fold = r * 0.34
        draw.line([(x0, y1), (x0, y0), (x1 - fold, y0), (x1, y0 + fold), (x1, y1), (x0, y1)],
                  fill=color, width=w, joint="curve")
        draw.line([(x1 - fold, y0), (x1 - fold, y0 + fold), (x1, y0 + fold)],
                  fill=color, width=w, joint="curve")
        for frac in (-0.18, 0.14, 0.46):
            draw.line([(x0 + r * 0.22, cy + r * frac), (x1 - r * 0.22, cy + r * frac)],
                      fill=color, width=w)
        # 書籤緞帶
        bx = cx + r * 0.28
        draw.polygon([(bx - r * 0.13, y0 + fold + r * 0.06), (bx + r * 0.13, y0 + fold + r * 0.06),
                      (bx + r * 0.13, cy - r * 0.42), (bx, cy - r * 0.56),
                      (bx - r * 0.13, cy - r * 0.42)], fill=color)
    else:  # chat 對話框
        x0, y0, x1, y1 = cx - r * 0.8, cy - r * 0.6, cx + r * 0.8, cy + r * 0.45
        draw.rounded_rectangle([x0, y0, x1, y1], radius=r * 0.3, outline=color, width=w)
        draw.polygon([(cx - r * 0.35, y1 - 2), (cx - r * 0.35, cy + r * 0.85),
                      (cx + r * 0.15, y1 - 2)], fill=color)
        for dx in (-0.4, 0.0, 0.4):
            draw.ellipse([cx + r * dx - r * 0.09, cy - r * 0.16,
                          cx + r * dx + r * 0.09, cy + r * 0.02], fill=color)


def generate_image() -> bytes:
    """用 Pillow 產生 2500x1686 PNG：奶油底、粉彩圓角卡、圖示、深色字。

    主標約 132px、副標約 60px、卡片內距 ≥40px，文字寬度自動縮放不截斷。
    """
    from PIL import Image, ImageDraw, ImageFilter

    menus = get_menus()
    img = Image.new("RGB", (WIDTH, HEIGHT), BG_COLOR)
    shadow = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    margin, radius = 46, 72  # 內距 46px ≥ 40px
    cards = []
    for i in range(len(menus)):
        b = cell_bounds(i)
        x0, y0 = b["x"] + margin, b["y"] + margin
        x1, y1 = b["x"] + b["width"] - margin, b["y"] + b["height"] - margin
        cards.append((x0, y0, x1, y1))
        sd.rounded_rectangle([x0, y0 + 16, x1, y1 + 16], radius=radius,
                             fill=(180, 150, 120, 90))
    img.paste(Image.alpha_composite(
        img.convert("RGBA"), shadow.filter(ImageFilter.GaussianBlur(18))).convert("RGB"),
        (0, 0))
    draw = ImageDraw.Draw(img)
    for i, menu in enumerate(menus):
        x0, y0, x1, y1 = cards[i]
        icon_bg, icon_color = ICON_STYLES[i % len(ICON_STYLES)]
        draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=menu["color"])
        cx, cy = (x0 + x1) / 2, y0 + (y1 - y0) * 0.33
        ir = 128
        draw.ellipse([cx - ir, cy - ir, cx + ir, cy + ir], fill=icon_bg)
        _draw_icon(draw, menu["icon"], cx, cy, 92, icon_color)
        max_text_w = (x1 - x0) - 80  # 左右各留 ≥40px
        title_font = _fit_font(draw, menu["label"], 132, max_text_w)
        sub_font = _fit_font(draw, menu["subtitle"], 60, max_text_w)
        draw.text((cx, y0 + (y1 - y0) * 0.65), menu["label"], font=title_font,
                  fill=TITLE_COLOR, anchor="mm")
        draw.text((cx, y0 + (y1 - y0) * 0.83), menu["subtitle"], font=sub_font,
                  fill=SUBTITLE_COLOR, anchor="mm")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# --------------------------------------------------------------------------
# 規格檢查（dry-run 與部署前共用）
# --------------------------------------------------------------------------
def _png_size(png: bytes):
    if png[:8] != b"\x89PNG\r\n\x1a\n" or len(png) < 24:
        return None
    width, height = struct.unpack(">II", png[16:24])  # IHDR
    return width, height


def spec_checks(payload: dict, image_png: bytes) -> dict:
    """尺寸/大小/bounds 並集與重疊檢查；回傳 dict，ok=False 表示不可部署。"""
    areas = payload.get("areas", [])
    bounds = [a["bounds"] for a in areas]
    overlaps = 0
    for i in range(len(bounds)):
        for j in range(i + 1, len(bounds)):
            a, b = bounds[i], bounds[j]
            ox = min(a["x"] + a["width"], b["x"] + b["width"]) - max(a["x"], b["x"])
            oy = min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"])
            if ox > 0 and oy > 0:
                overlaps += ox * oy
    bounds_area = sum(b["width"] * b["height"] for b in bounds)
    within = all(0 <= b["x"] and 0 <= b["y"]
                 and b["x"] + b["width"] <= WIDTH
                 and b["y"] + b["height"] <= HEIGHT for b in bounds)
    size = _png_size(image_png)
    checks = {
        "image_size": size,
        "image_bytes": len(image_png),
        "image_within_900kb": len(image_png) <= MAX_IMAGE_BYTES,
        "areas": len(areas),
        "bounds_area": bounds_area,
        "canvas_area": WIDTH * HEIGHT,
        "bounds_union_full": within and overlaps == 0 and bounds_area == WIDTH * HEIGHT,
        "bounds_overlap_area": overlaps,
        "acts": [a["action"].get("data") for a in areas],
    }
    checks["ok"] = (
        size == (WIDTH, HEIGHT)
        and checks["image_within_900kb"]
        and len(areas) == 6
        and checks["bounds_union_full"]
        and payload.get("name") == MENU_NAME
        and payload.get("chatBarText") == CHAT_BAR_TEXT
        and payload.get("selected") is True
    )
    return checks


def print_spec_checks(payload: dict, image_png: bytes) -> dict:
    checks = spec_checks(payload, image_png)
    sel = font_selection()
    print(f"選單定義來源：{REGISTRY_SOURCE}")
    print(f"字型：{sel['path']}（index={sel['index']}）"
          + (f"；粉圓子集缺字 {''.join(sel['missing_in_huninn'])}，"
             "已 fallback 系統 Noto CJK" if sel["fallback"] else "（粉圓，glyph 齊全）"))
    print(f"規格檢查：圖片 {checks['image_size']}、{checks['image_bytes']} bytes"
          f"（≤900KB：{checks['image_within_900kb']}）、六格 bounds 並集覆蓋全畫布："
          f"{checks['bounds_union_full']}（面積 {checks['bounds_area']}/"
          f"{checks['canvas_area']}，重疊面積 {checks['bounds_overlap_area']}）")
    print(f"acts：{checks['acts']}")
    print(f"規格檢查結果：{'PASS' if checks['ok'] else 'FAIL'}")
    return checks


# --------------------------------------------------------------------------
# LINE API 安全部署（規格第 10 節）
# --------------------------------------------------------------------------
def _api(token: str, method: str, url: str, body: bytes = None,
         content_type: str = "application/json") -> dict:
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if body is not None:
        req.add_header("Content-Type", content_type)
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else {}


def get_token(from_secret_manager: bool, project: str) -> str:
    """Token 只來自環境變數或 Secret Manager，永不印出值。"""
    if from_secret_manager:
        out = subprocess.run(
            ["gcloud", "secrets", "versions", "access", "latest",
             "--secret=LINE_CHANNEL_ACCESS_TOKEN", f"--project={project}"],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()
    token = os.environ.get("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
    if not token:
        sys.exit("未設定 LINE_CHANNEL_ACCESS_TOKEN 環境變數，"
                 "或改用 --from-secret-manager（見 script docstring）。")
    return token


def _get_old_default_id(token: str):
    """記錄舊 default ID；404/無預設容忍並記錄，其他錯誤中止部署。"""
    try:
        result = _api(token, "GET", f"{API_BASE}/v2/bot/user/all/richmenu")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            print("舊 default：無（GET 回 404，可能是未設定或由 OA Manager 設定）")
            return None
        raise
    old_id = (result or {}).get("richMenuId")
    print(f"舊 default ID：{old_id or '無（回應無 richMenuId）'}")
    return old_id


def setup(token: str, image_png: bytes, replace: bool = False) -> str:
    """安全部署 V2.1 並設為預設；回傳新 richMenuId。

    順序：記錄舊 default -> validate（成功才 create）-> create -> 上傳圖片
    -> 設預設 -> GET 驗證。預設保留舊選單；replace 只在成功後刪其他同名
    選單，且永不刪舊 default ID 與新 ID。
    """
    payload = build_rich_menu_payload()
    checks = spec_checks(payload, image_png)
    if not checks["ok"]:
        raise RuntimeError(f"本地規格檢查未通過，不呼叫 LINE API：{checks}")

    old_id = _get_old_default_id(token)

    # validate 失敗直接拋出，絕不 create（規格 10.1 第 4 步）
    _api(token, "POST", f"{API_BASE}/v2/bot/richmenu/validate",
         json.dumps(payload).encode())
    print("validate：PASS")

    created = _api(token, "POST", f"{API_BASE}/v2/bot/richmenu",
                   json.dumps(payload).encode())
    new_id = created.get("richMenuId")
    if not new_id:
        raise RuntimeError(f"create 未回 richMenuId：{created}")
    print(f"新 Rich Menu ID：{new_id}（舊 default ID：{old_id or '無'}）")
    try:
        _api(token, "POST", f"{DATA_API_BASE}/v2/bot/richmenu/{new_id}/content",
             image_png, content_type="image/png")
        _api(token, "POST", f"{API_BASE}/v2/bot/user/all/richmenu/{new_id}", b"")
        verified = _api(token, "GET", f"{API_BASE}/v2/bot/user/all/richmenu")
    except Exception:
        print(f"部署中斷：新選單 {new_id} 已建立但未確認設為預設；"
              f"舊 default {old_id or '無'} 未更動、未刪除。")
        raise
    if (verified or {}).get("richMenuId") != new_id:
        raise RuntimeError(
            f"GET 驗證失敗：目前 default={verified}，預期 {new_id}；"
            f"舊 default {old_id or '無'} 仍保留，可回滾。")
    print(f"GET 驗證：default 已是新 ID {new_id}")

    if replace:
        existing = _api(token, "GET", f"{API_BASE}/v2/bot/richmenu/list")
        for menu in existing.get("richmenus", []):
            menu_id = menu.get("richMenuId")
            if menu.get("name") != MENU_NAME:
                continue
            if menu_id in (new_id, old_id):
                print(f"--replace：保留 {menu_id}"
                      f"（{'新選單' if menu_id == new_id else '舊 default，回滾用'}）")
                continue
            _api(token, "DELETE", f"{API_BASE}/v2/bot/richmenu/{menu_id}")
            print(f"--replace：已刪除同名舊選單 {menu_id}")
    else:
        print("舊選單保留未刪除（觀察期後再清理；--replace 才刪同名）。")

    LAST_DEPLOYMENT.update({"old_id": old_id, "new_id": new_id})
    print(f"部署完成：舊 ID={old_id or '無'} -> 新 ID={new_id}")
    if old_id:
        print(f"回滾指令：POST /v2/bot/user/all/richmenu/{old_id}")
    else:
        print("回滾指令：原本無 API default，如需回復執行 "
              "DELETE /v2/bot/user/all/richmenu")
    return new_id


RELEASE_MANIFEST = os.path.join(_HERE, "rich_menu_release.json")


def _sha256(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def _require_approval() -> None:
    if os.environ.get("APPROVE_PRODUCTION_RELEASE", "") != "YES":
        raise SystemExit("缺少正式發布批准：請確認測試帳號驗收通過後，"
                         "以 APPROVE_PRODUCTION_RELEASE=YES 執行。未呼叫 LINE API。")


def stage_candidate(token: str, image_png: bytes, test_user_id: str = "",
                    manifest_path: str = RELEASE_MANIFEST) -> str:
    """建立候選選單（不切全體預設）；可只掛到獲准測試帳號。回傳新 ID。"""
    payload = build_rich_menu_payload()
    checks = spec_checks(payload, image_png)
    if not checks["ok"]:
        raise RuntimeError(f"本地規格檢查未通過，不呼叫 LINE API：{checks}")
    old_id = _get_old_default_id(token)
    _api(token, "POST", f"{API_BASE}/v2/bot/richmenu/validate",
         json.dumps(payload).encode())
    print("validate：PASS")
    created = _api(token, "POST", f"{API_BASE}/v2/bot/richmenu",
                   json.dumps(payload).encode())
    new_id = created.get("richMenuId")
    if not new_id:
        raise RuntimeError(f"create 未回 richMenuId：{created}")
    manifest = {
        "menu_name": MENU_NAME, "old_default_id": old_id, "new_id": new_id,
        "payload_sha256": _sha256(json.dumps(payload, sort_keys=True).encode()),
        "image_sha256": _sha256(image_png), "image_uploaded": False,
        "test_user_linked": False, "promoted": False,
    }

    def save():
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
            f.write("\n")

    save()  # 先記下新 ID，失敗也不盲目重建
    print(f"候選 Rich Menu ID：{new_id}（已記入 {manifest_path}）")
    _api(token, "POST", f"{DATA_API_BASE}/v2/bot/richmenu/{new_id}/content",
         image_png, content_type="image/png")
    manifest["image_uploaded"] = True
    save()
    if test_user_id:
        _api(token, "POST",
             f"{API_BASE}/v2/bot/user/{test_user_id}/richmenu/{new_id}", b"")
        manifest["test_user_linked"] = True
        save()
        print("已只掛到測試帳號（個別掛載）；全體預設未變更。")
    print(f"全體預設仍是：{old_id or '無'}。驗收後再用 --promote {new_id}。")
    return new_id


def promote(token: str, new_id: str) -> None:
    """人工批准後設為全體預設並 GET 驗證。"""
    _require_approval()
    old_id = _get_old_default_id(token)
    _api(token, "POST", f"{API_BASE}/v2/bot/user/all/richmenu/{new_id}", b"")
    verified = _api(token, "GET", f"{API_BASE}/v2/bot/user/all/richmenu")
    if (verified or {}).get("richMenuId") != new_id:
        raise RuntimeError(f"GET 驗證失敗：目前 default={verified}，預期 {new_id}")
    print(f"全體預設已切換：{old_id or '無'} -> {new_id}（GET 驗證通過）")
    print("已開啟的聊天室可能要重新進入才會看到新選單。")
    if old_id:
        print(f"回滾：APPROVE_PRODUCTION_RELEASE=YES ... --rollback {old_id}")
    else:
        print("回滾：APPROVE_PRODUCTION_RELEASE=YES ... --rollback none")


def rollback(token: str, old_id: str) -> None:
    """人工批准後恢復舊全體預設；none 表示原本無 API default。"""
    _require_approval()
    if old_id.lower() == "none":
        _api(token, "DELETE", f"{API_BASE}/v2/bot/user/all/richmenu")
        print("已解除 API 全體預設（恢復原本無 API default 的狀態）。")
        return
    _api(token, "POST", f"{API_BASE}/v2/bot/user/all/richmenu/{old_id}", b"")
    verified = _api(token, "GET", f"{API_BASE}/v2/bot/user/all/richmenu")
    if (verified or {}).get("richMenuId") != old_id:
        raise RuntimeError(f"回滾 GET 驗證失敗：目前 default={verified}")
    print(f"已回滾全體預設到 {old_id}。個別掛載的使用者需另外檢查。")


def main() -> None:
    ap = argparse.ArgumentParser(description="建立 Carol Rich Menu V2.1 圖文選單")
    ap.add_argument("--dry-run", action="store_true",
                    help="只產生圖片與 JSON 並印 payload/規格檢查，不呼叫 API")
    ap.add_argument("--image", default=os.path.join(_HERE, "rich_menu_v21.png"))
    ap.add_argument("--json", default=os.path.join(_HERE, "rich_menu_v21.json"))
    ap.add_argument("--replace", action="store_true",
                    help="部署成功後刪除其他同名舊選單（永不刪舊 default）")
    ap.add_argument("--from-secret-manager", action="store_true")
    ap.add_argument("--project", default="sinuous-land-517402-v0")
    ap.add_argument("--test-user-id", default="",
                    help="候選階段只掛到這個獲准的測試帳號")
    ap.add_argument("--promote", metavar="RICH_MENU_ID",
                    help="設為全體預設（需 APPROVE_PRODUCTION_RELEASE=YES）")
    ap.add_argument("--rollback", metavar="OLD_ID_OR_NONE",
                    help="恢復舊全體預設（需 APPROVE_PRODUCTION_RELEASE=YES）")
    args = ap.parse_args()
    if args.promote or args.rollback:
        _require_approval()  # 先擋，避免讀 token
        token = get_token(args.from_secret_manager, args.project)
        if args.promote:
            promote(token, args.promote)
        else:
            rollback(token, args.rollback)
        return

    payload = build_rich_menu_payload()
    image_png = generate_image()
    with open(args.image, "wb") as f:
        f.write(image_png)
    with open(args.json, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"圖片已產生：{args.image}（{WIDTH}x{HEIGHT}，{len(image_png)} bytes）")
    print(f"JSON 已產生：{args.json}")
    checks = print_spec_checks(payload, image_png)
    if not checks["ok"]:
        sys.exit("規格檢查 FAIL，未呼叫 LINE API。")

    if args.dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        print("dry-run：未呼叫 LINE API。")
        return

    token = get_token(args.from_secret_manager, args.project)
    stage_candidate(token, image_png, test_user_id=args.test_user_id)


if __name__ == "__main__":
    main()
