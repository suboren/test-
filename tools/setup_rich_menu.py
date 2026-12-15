#!/usr/bin/env python3
"""建立 LINE Rich Menu 圖文選單（6 格）並設為預設，讓 Carol 可點選、也可打字。

格子（3 欄 x 2 列，2500x1686）：
    保單健診 | 理賠預審 | 條款查詢
    同步保單 | 找顧問   | 主選單
點選等同送出對應文字指令；使用者打字照常運作（雙模式並存）。

Token 取得（不要把 token 寫進程式或聊天）：
    方法 A（環境變數）：
        export LINE_CHANNEL_ACCESS_TOKEN=...   # 從 Secret Manager 讀出後注入
        python3 tools/setup_rich_menu.py
    方法 B（Cloud Shell 直接讀 Secret Manager，不印出值）：
        python3 tools/setup_rich_menu.py --from-secret-manager
        # 內部執行 gcloud secrets versions access latest
        #   --secret=LINE_CHANNEL_ACCESS_TOKEN --project=sinuous-land-517402-v0

其他選項：
    --dry-run        只產生圖片與 payload 並印出，不呼叫 LINE API
    --image PATH     圖片輸出路徑（預設 tools/rich_menu.png）
    --replace        先刪除同名舊 rich menu 再建立（避免累積）
    --project ID     Secret Manager 專案（預設 sinuous-land-517402-v0）

流程：產生圖片 -> POST /v2/bot/richmenu 建立 -> POST 上傳圖片
      -> POST /v2/bot/user/all/richmenu/{id} 設為預設。
"""
import argparse
import io
import json
import os
import subprocess
import sys
import urllib.request

WIDTH, HEIGHT = 2500, 1686
COLS, ROWS = 3, 2
MENU_NAME = "carol-main-menu"
CHAT_BAR_TEXT = "功能選單"
API_BASE = "https://api.line.me"
DATA_API_BASE = "https://api-data.line.me"

# (標籤, 點選送出的文字) — 與 app/flex_menus.py QUICK_REPLY_ITEMS 對齊
CELLS = [
    ("保單健診", "保單健診"),
    ("理賠預審", "理賠預審"),
    ("條款查詢", "條款查詢"),
    ("同步保單", "同步保單"),
    ("找顧問", "找顧問"),
    ("主選單", "主選單"),
]
# 設計：奶油底 + 粉彩圓角卡片 + 簡筆圖示 + 粉圓圓體字
BG_COLOR = "#FFF6EA"
TITLE_COLOR = "#4A3F35"
SUBTITLE_COLOR = "#9A8B7A"
# (卡片底色, 圖示圓底色, 圖示線色)
CELL_STYLES = [
    ("#FFE3EC", "#FFB3C6", "#C2436B"),  # 保單健診 粉
    ("#DFF3E4", "#A7DDB5", "#2E7D52"),  # 理賠預審 綠
    ("#E1ECFF", "#AFCBFF", "#3D63A8"),  # 條款查詢 藍
    ("#FFF0D6", "#FFD9A0", "#B57708"),  # 同步保單 橘
    ("#EFE4FF", "#CDB2FF", "#6D4BA8"),  # 找顧問 紫
    ("#DFF6F3", "#9FE3DA", "#1F7A6D"),  # 主選單 青
]
SUBTITLES = [
    "保障缺口一次看",
    "就醫前先估算",
    "想問的直接點",
    "最新資料馬上更新",
    "真人協助你",
    "所有功能在這裡",
]

_HERE = os.path.dirname(os.path.abspath(__file__))
FONT_CANDIDATES = [
    os.path.join(_HERE, "fonts", "jf-openhuninn-subset.ttf"),  # jf open 粉圓（OFL）
    os.path.join(_HERE, "fonts", "jf-openhuninn-2.1.ttf"),
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]


def cell_bounds(index: int) -> dict:
    """第 index 格（左到右、上到下）的 bounds；欄寬餘數分配給前幾欄，完整覆蓋畫布。"""
    col, row = index % COLS, index // COLS
    widths = [WIDTH // COLS + (1 if i < WIDTH % COLS else 0) for i in range(COLS)]
    heights = [HEIGHT // ROWS + (1 if i < HEIGHT % ROWS else 0) for i in range(ROWS)]
    return {
        "x": sum(widths[:col]),
        "y": sum(heights[:row]),
        "width": widths[col],
        "height": heights[row],
    }


def build_rich_menu_payload() -> dict:
    """LINE Messaging API create rich menu 的 JSON payload。"""
    return {
        "size": {"width": WIDTH, "height": HEIGHT},
        "selected": True,
        "name": MENU_NAME,
        "chatBarText": CHAT_BAR_TEXT,
        "areas": [
            {
                "bounds": cell_bounds(i),
                "action": {"type": "message", "label": label, "text": text},
            }
            for i, (label, text) in enumerate(CELLS)
        ],
    }


def _load_font(size: int):
    from PIL import ImageFont

    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _draw_icon(draw, kind: str, cx: float, cy: float, r: float, color: str) -> None:
    """簡筆圖示（線條風）：心電圖/盾牌/文件/同步箭頭/對話框/格子。"""
    w = max(10, int(r * 0.16))
    if kind == 0:  # 心電圖
        pts = [(cx - r * 0.75, cy), (cx - r * 0.35, cy), (cx - r * 0.15, cy - r * 0.55),
               (cx + r * 0.15, cy + r * 0.55), (cx + r * 0.35, cy), (cx + r * 0.75, cy)]
        draw.line(pts, fill=color, width=w, joint="curve")
    elif kind == 1:  # 盾牌 + 勾
        draw.polygon([(cx, cy - r * 0.8), (cx + r * 0.65, cy - r * 0.5),
                      (cx + r * 0.65, cy + r * 0.15), (cx, cy + r * 0.85),
                      (cx - r * 0.65, cy + r * 0.15), (cx - r * 0.65, cy - r * 0.5)],
                     outline=color, width=w)
        draw.line([(cx - r * 0.32, cy), (cx - r * 0.05, cy + r * 0.3),
                   (cx + r * 0.38, cy - r * 0.3)], fill=color, width=w, joint="curve")
    elif kind == 2:  # 文件
        x0, y0, x1, y1 = cx - r * 0.55, cy - r * 0.8, cx + r * 0.55, cy + r * 0.8
        draw.rounded_rectangle([x0, y0, x1, y1], radius=r * 0.18, outline=color, width=w)
        for i, frac in enumerate((-0.35, 0.0, 0.35)):
            draw.line([(x0 + r * 0.25, cy + r * frac),
                       (x1 - r * (0.25 if i < 2 else 0.5), cy + r * frac)],
                      fill=color, width=w)
    elif kind == 3:  # 同步箭頭（兩段弧 + 箭頭）
        for start_a, end_a in ((30, 160), (210, 340)):
            draw.arc([cx - r * 0.7, cy - r * 0.7, cx + r * 0.7, cy + r * 0.7],
                     start=start_a, end=end_a, fill=color, width=w)
        import math
        for ang in (160, 340):
            rad = math.radians(ang)
            tx, ty = cx + r * 0.7 * math.cos(rad), cy + r * 0.7 * math.sin(rad)
            draw.polygon([(tx, ty),
                          (tx - r * 0.38 * math.cos(rad - 0.5), ty - r * 0.38 * math.sin(rad - 0.5)),
                          (tx - r * 0.38 * math.cos(rad + 0.5), ty - r * 0.38 * math.sin(rad + 0.5))],
                         fill=color)
    elif kind == 4:  # 對話框
        x0, y0, x1, y1 = cx - r * 0.8, cy - r * 0.6, cx + r * 0.8, cy + r * 0.45
        draw.rounded_rectangle([x0, y0, x1, y1], radius=r * 0.3, outline=color, width=w)
        draw.polygon([(cx - r * 0.35, y1 - 2), (cx - r * 0.35, cy + r * 0.85),
                      (cx + r * 0.15, y1 - 2)], fill=color)
        for dx in (-0.4, 0.0, 0.4):
            draw.ellipse([cx + r * dx - r * 0.09, cy - r * 0.16,
                          cx + r * dx + r * 0.09, cy + r * 0.02], fill=color)
    else:  # 格子選單
        s_ = r * 0.62
        for dx in (-s_, 0.12 * r):
            for dy in (-s_, 0.12 * r):
                draw.rounded_rectangle([cx + dx, cy + dy, cx + dx + s_ - 0.12 * r,
                                        cy + dy + s_ - 0.12 * r],
                                       radius=r * 0.16, fill=color)


def generate_image() -> bytes:
    """用 Pillow 產生 2500x1686 PNG：奶油底、粉彩圓角卡片、圖示、粉圓字。"""
    from PIL import Image, ImageDraw, ImageFilter

    img = Image.new("RGB", (WIDTH, HEIGHT), BG_COLOR)
    # 柔和陰影層
    shadow = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    margin, gap, radius = 46, 36, 72
    cards = []
    for i in range(len(CELLS)):
        b = cell_bounds(i)
        x0, y0 = b["x"] + margin, b["y"] + margin
        x1, y1 = b["x"] + b["width"] - margin, b["y"] + b["height"] - margin
        cards.append((x0, y0, x1, y1))
        sd.rounded_rectangle([x0, y0 + 16, x1, y1 + 16], radius=radius, fill=(180, 150, 120, 90))
    img.paste(Image.alpha_composite(img.convert("RGBA"),
                                    shadow.filter(ImageFilter.GaussianBlur(18))).convert("RGB"), (0, 0))
    draw = ImageDraw.Draw(img)
    title_font = _load_font(148)
    sub_font = _load_font(64)
    for i, (label, _text) in enumerate(CELLS):
        x0, y0, x1, y1 = cards[i]
        card_bg, icon_bg, icon_color = CELL_STYLES[i % len(CELL_STYLES)]
        draw.rounded_rectangle([x0, y0, x1, y1], radius=radius, fill=card_bg)
        cx, cy = (x0 + x1) / 2, y0 + (y1 - y0) * 0.34
        ir = 128
        draw.ellipse([cx - ir, cy - ir, cx + ir, cy + ir], fill=icon_bg)
        _draw_icon(draw, i, cx, cy, 92, icon_color)
        draw.text((cx, y0 + (y1 - y0) * 0.66), label, font=title_font,
                  fill=TITLE_COLOR, anchor="mm")
        draw.text((cx, y0 + (y1 - y0) * 0.83), SUBTITLES[i], font=sub_font,
                  fill=SUBTITLE_COLOR, anchor="mm")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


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


def setup(token: str, image_png: bytes, replace: bool = False) -> str:
    """建立 rich menu、上傳圖片、設為預設；回傳 richMenuId。"""
    if replace:
        existing = _api(token, "GET", f"{API_BASE}/v2/bot/richmenu/list")
        for menu in existing.get("richmenus", []):
            if menu.get("name") == MENU_NAME:
                _api(token, "DELETE", f"{API_BASE}/v2/bot/richmenu/{menu['richMenuId']}")
    created = _api(token, "POST", f"{API_BASE}/v2/bot/richmenu",
                   json.dumps(build_rich_menu_payload()).encode())
    rich_menu_id = created["richMenuId"]
    _api(token, "POST", f"{DATA_API_BASE}/v2/bot/richmenu/{rich_menu_id}/content",
         image_png, content_type="image/png")
    _api(token, "POST", f"{API_BASE}/v2/bot/user/all/richmenu/{rich_menu_id}", b"")
    return rich_menu_id


def main() -> None:
    ap = argparse.ArgumentParser(description="建立 Carol Rich Menu 圖文選單")
    ap.add_argument("--dry-run", action="store_true", help="只產生圖片與 payload，不呼叫 API")
    ap.add_argument("--image", default=os.path.join(os.path.dirname(__file__), "rich_menu.png"))
    ap.add_argument("--replace", action="store_true", help="先刪除同名舊選單")
    ap.add_argument("--from-secret-manager", action="store_true")
    ap.add_argument("--project", default="sinuous-land-517402-v0")
    args = ap.parse_args()

    image_png = generate_image()
    with open(args.image, "wb") as f:
        f.write(image_png)
    print(f"圖片已產生：{args.image}（{WIDTH}x{HEIGHT}，{len(image_png)} bytes）")

    if args.dry_run:
        print(json.dumps(build_rich_menu_payload(), ensure_ascii=False, indent=2))
        print("dry-run：未呼叫 LINE API。")
        return

    token = get_token(args.from_secret_manager, args.project)
    rich_menu_id = setup(token, image_png, replace=args.replace)
    print(f"Rich Menu 已建立並設為預設：{rich_menu_id}")


if __name__ == "__main__":
    main()
