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
CELL_COLORS = ["#1B4F72", "#117864", "#2E4053", "#2E4053", "#117864", "#1B4F72"]

FONT_CANDIDATES = [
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


def generate_image() -> bytes:
    """用 Pillow 產生 2500x1686 PNG：深藍格線 + 置中文字標籤。"""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (WIDTH, HEIGHT), "#FFFFFF")
    draw = ImageDraw.Draw(img)
    font = _load_font(150)
    for i, (label, _text) in enumerate(CELLS):
        b = cell_bounds(i)
        draw.rectangle(
            [b["x"], b["y"], b["x"] + b["width"] - 1, b["y"] + b["height"] - 1],
            fill=CELL_COLORS[i % len(CELL_COLORS)],
            outline="#FFFFFF",
            width=6,
        )
        draw.text(
            (b["x"] + b["width"] / 2, b["y"] + b["height"] / 2),
            label,
            font=font,
            fill="#FFFFFF",
            anchor="mm",
        )
    buf = io.BytesIO()
    img.save(buf, format="PNG")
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
