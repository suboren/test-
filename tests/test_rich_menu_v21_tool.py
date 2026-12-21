"""Rich Menu V2.1 工具測試（tools/setup_rich_menu.py）。

只 mock _api，不呼叫 LINE API。規格：LINE_BOT_RICH_MENU_V2.1 第 2、5、10 節。
"""
import importlib.util
import io
import json
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

EXPECTED = [
    ("保單健診", "保障缺口一次看", "act=menu_checkup"),
    ("理賠試算", "預估可理賠金額", "act=menu_claim_calc"),
    ("商品比較", "自選兩款並排比較", "act=menu_product_cmp"),
    ("我的保單", "查詢明細・更新資料", "act=menu_my_policies"),
    ("理賠指南", "申請流程・文件清單", "act=menu_claim_guide"),
    ("找顧問", "真人專業協助", "act=menu_advisor"),
]
EXPECTED_BOUNDS = [
    {"x": 0, "y": 0, "width": 833, "height": 843},
    {"x": 833, "y": 0, "width": 833, "height": 843},
    {"x": 1666, "y": 0, "width": 834, "height": 843},
    {"x": 0, "y": 843, "width": 833, "height": 843},
    {"x": 833, "y": 843, "width": 833, "height": 843},
    {"x": 1666, "y": 843, "width": 834, "height": 843},
]


def _load_tool():
    path = ROOT / "tools" / "setup_rich_menu.py"
    spec = importlib.util.spec_from_file_location("setup_rich_menu_v21", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def tool():
    return _load_tool()


@pytest.fixture(scope="module")
def image_png(tool):
    return tool.generate_image()


def test_payload_six_cells_acts_and_bounds(tool):
    payload = tool.build_rich_menu_payload()
    assert payload["size"] == {"width": 2500, "height": 1686}
    assert payload["selected"] is True
    assert payload["name"] == "main-richmenu-v2.1"
    assert payload["chatBarText"] == "功能選單"
    areas = payload["areas"]
    assert len(areas) == 6
    assert [a["bounds"] for a in areas] == EXPECTED_BOUNDS
    for area, (label, _subtitle, data) in zip(areas, EXPECTED):
        assert area["action"] == {
            "type": "postback",
            "label": label,
            "data": data,
            "displayText": label,
        }
    # 圖片文案（label/subtitle）與 payload 同源
    menus = tool.get_menus()
    assert [(m["label"], m["subtitle"], f"act={m['action']}")
            for m in menus] == EXPECTED
    assert [m["color"] for m in menus] == [
        "#DFECE2", "#DCE9F5", "#E9E3F5", "#F6ECD5", "#F6E5D8", "#F3DFE7"]


def test_bounds_full_coverage_zero_overlap(tool):
    bounds = [a["bounds"] for a in tool.build_rich_menu_payload()["areas"]]
    # 全部在畫布內
    for b in bounds:
        assert 0 <= b["x"] and b["x"] + b["width"] <= 2500
        assert 0 <= b["y"] and b["y"] + b["height"] <= 1686
    # 零重疊
    for i in range(len(bounds)):
        for j in range(i + 1, len(bounds)):
            a, b = bounds[i], bounds[j]
            ox = min(a["x"] + a["width"], b["x"] + b["width"]) - max(a["x"], b["x"])
            oy = min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"])
            assert ox <= 0 or oy <= 0, f"bounds {i} 與 {j} 重疊"
    # 面積合計 = 畫布（配合在畫布內 + 零重疊 => 並集全覆蓋）
    assert sum(b["width"] * b["height"] for b in bounds) == 2500 * 1686


def test_image_size_and_bytes(tool, image_png):
    assert image_png[:8] == b"\x89PNG\r\n\x1a\n"
    from PIL import Image
    img = Image.open(io.BytesIO(image_png))
    assert img.size == (2500, 1686)
    assert len(image_png) <= 900 * 1024
    checks = tool.spec_checks(tool.build_rich_menu_payload(), image_png)
    assert checks["ok"] is True
    assert checks["bounds_union_full"] is True
    assert checks["bounds_overlap_area"] == 0


def test_generated_files_exist_and_match(tool):
    png_path = ROOT / "tools" / "rich_menu_v21.png"
    json_path = ROOT / "tools" / "rich_menu_v21.json"
    assert png_path.exists() and json_path.exists()
    png = png_path.read_bytes()
    from PIL import Image
    assert Image.open(io.BytesIO(png)).size == (2500, 1686)
    assert len(png) <= 900 * 1024
    assert json.loads(json_path.read_text(encoding="utf-8")) == \
        tool.build_rich_menu_payload()


class FakeAPI:
    """記錄呼叫的 _api 替身；可設定舊 default / validate 失敗 / 選單清單。"""

    def __init__(self, old_id="richmenu-old", validate_fails=False,
                 menus=None, old_default_404=False):
        self.calls = []
        self.old_id = old_id
        self.validate_fails = validate_fails
        self.menus = menus or []
        self.old_default_404 = old_default_404
        self.default_id = old_id

    def __call__(self, token, method, url, body=None,
                 content_type="application/json"):
        self.calls.append((method, url))
        if method == "GET" and url.endswith("/v2/bot/user/all/richmenu"):
            if self.old_default_404 and self.default_id == self.old_id:
                raise urllib.error.HTTPError(url, 404, "not found", None, None)
            return {"richMenuId": self.default_id} if self.default_id else {}
        if url.endswith("/v2/bot/richmenu/validate"):
            if self.validate_fails:
                raise RuntimeError("validate failed")
            return {}
        if method == "POST" and url.endswith("/v2/bot/richmenu"):
            return {"richMenuId": "richmenu-new"}
        if method == "GET" and url.endswith("/v2/bot/richmenu/list"):
            return {"richmenus": self.menus}
        if method == "POST" and "/v2/bot/user/all/richmenu/" in url:
            self.default_id = url.rsplit("/", 1)[-1]
            return {}
        return {}

    @property
    def deletes(self):
        return [url for method, url in self.calls if method == "DELETE"]


def test_validate_failure_does_not_create(tool, image_png, monkeypatch):
    fake = FakeAPI(validate_fails=True)
    monkeypatch.setattr(tool, "_api", fake)
    with pytest.raises(RuntimeError, match="validate failed"):
        tool.setup("dummy-token", image_png)
    # 先記錄舊 default、validate 失敗後絕不 create / 上傳 / 設預設 / 刪除
    assert fake.calls[0] == ("GET", "https://api.line.me/v2/bot/user/all/richmenu")
    assert ("POST", "https://api.line.me/v2/bot/richmenu") not in fake.calls
    assert not any("/content" in url for _m, url in fake.calls)
    assert not any("/user/all/richmenu/" in url for _m, url in fake.calls)
    assert fake.deletes == []


def test_setup_keeps_old_menu_by_default(tool, image_png, monkeypatch, capsys):
    fake = FakeAPI(old_id="richmenu-old")
    monkeypatch.setattr(tool, "_api", fake)
    new_id = tool.setup("dummy-token", image_png)  # replace=False 預設
    assert new_id == "richmenu-new"
    assert fake.deletes == []  # 舊選單保留，含舊 default
    # 安全順序：GET 舊 default -> validate -> create -> 上傳 -> 設預設 -> GET 驗證
    assert fake.calls == [
        ("GET", "https://api.line.me/v2/bot/user/all/richmenu"),
        ("POST", "https://api.line.me/v2/bot/richmenu/validate"),
        ("POST", "https://api.line.me/v2/bot/richmenu"),
        ("POST", "https://api-data.line.me/v2/bot/richmenu/richmenu-new/content"),
        ("POST", "https://api.line.me/v2/bot/user/all/richmenu/richmenu-new"),
        ("GET", "https://api.line.me/v2/bot/user/all/richmenu"),
    ]
    out = capsys.readouterr().out
    assert "richmenu-old" in out and "richmenu-new" in out
    assert "POST /v2/bot/user/all/richmenu/richmenu-old" in out  # 回滾指令


def test_replace_never_deletes_old_default(tool, image_png, monkeypatch):
    fake = FakeAPI(old_id="richmenu-old", menus=[
        {"richMenuId": "richmenu-old", "name": tool.MENU_NAME},    # 舊 default 同名
        {"richMenuId": "richmenu-stale", "name": tool.MENU_NAME},  # 同名過期
        {"richMenuId": "richmenu-new", "name": tool.MENU_NAME},    # 新選單
        {"richMenuId": "richmenu-other", "name": "other-menu"},    # 不同名
    ])
    monkeypatch.setattr(tool, "_api", fake)
    tool.setup("dummy-token", image_png, replace=True)
    assert fake.deletes == [
        "https://api.line.me/v2/bot/richmenu/richmenu-stale"]


def test_no_old_default_404_tolerated(tool, image_png, monkeypatch):
    fake = FakeAPI(old_id=None, old_default_404=True)
    monkeypatch.setattr(tool, "_api", fake)
    assert tool.setup("dummy-token", image_png) == "richmenu-new"
    assert fake.deletes == []


def test_dry_run_writes_files_without_api(tool, tmp_path, monkeypatch):
    def forbidden_api(*args, **kwargs):
        raise AssertionError("dry-run 不可呼叫 LINE API")
    monkeypatch.setattr(tool, "_api", forbidden_api)
    image = tmp_path / "rich_menu_v21.png"
    payload_json = tmp_path / "rich_menu_v21.json"
    monkeypatch.setattr("sys.argv", [
        "setup_rich_menu.py", "--dry-run",
        "--image", str(image), "--json", str(payload_json)])
    tool.main()
    assert image.exists() and payload_json.exists()
    assert len(image.read_bytes()) <= 900 * 1024
    assert json.loads(payload_json.read_text(encoding="utf-8")) == \
        tool.build_rich_menu_payload()


# ---------------------------------------------------------------- 分段發布（規格 10.1）
def test_stage_candidate_never_changes_default(tool, image_png, monkeypatch, tmp_path):
    fake = FakeAPI(old_id="richmenu-old")
    monkeypatch.setattr(tool, "_api", fake)
    manifest = tmp_path / "release.json"
    new_id = tool.stage_candidate("dummy-token", image_png,
                                  test_user_id="Utest", manifest_path=str(manifest))
    assert new_id == "richmenu-new"
    assert fake.default_id == "richmenu-old"  # 全體預設未變
    assert not any(m == "POST" and "/user/all/richmenu/" in u for m, u in fake.calls)
    assert ("POST", "https://api.line.me/v2/bot/user/Utest/richmenu/richmenu-new") \
        in fake.calls
    assert fake.deletes == []
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["old_default_id"] == "richmenu-old" and data["new_id"] == "richmenu-new"
    assert data["image_uploaded"] and data["test_user_linked"] and not data["promoted"]


def test_stage_candidate_validate_failure_does_not_create(tool, image_png,
                                                          monkeypatch, tmp_path):
    fake = FakeAPI(validate_fails=True)
    monkeypatch.setattr(tool, "_api", fake)
    with pytest.raises(RuntimeError):
        tool.stage_candidate("t", image_png, manifest_path=str(tmp_path / "m.json"))
    assert ("POST", "https://api.line.me/v2/bot/richmenu") not in fake.calls


def test_promote_and_rollback_require_approval(tool, monkeypatch):
    fake = FakeAPI(old_id="richmenu-old")
    monkeypatch.setattr(tool, "_api", fake)
    monkeypatch.delenv("APPROVE_PRODUCTION_RELEASE", raising=False)
    with pytest.raises(SystemExit):
        tool.promote("t", "richmenu-new")
    with pytest.raises(SystemExit):
        tool.rollback("t", "richmenu-old")
    assert fake.calls == []
    monkeypatch.setenv("APPROVE_PRODUCTION_RELEASE", "YES")
    tool.promote("t", "richmenu-new")
    assert fake.default_id == "richmenu-new"
    tool.rollback("t", "richmenu-old")
    assert fake.default_id == "richmenu-old"


def test_cli_default_run_only_stages(tool, image_png, monkeypatch, tmp_path):
    fake = FakeAPI(old_id="richmenu-old")
    monkeypatch.setattr(tool, "_api", fake)
    monkeypatch.setattr(tool, "get_token", lambda *a: "t")
    monkeypatch.setattr(tool, "RELEASE_MANIFEST", str(tmp_path / "m.json"))
    monkeypatch.setattr(tool.stage_candidate, "__defaults__",
                        ("", str(tmp_path / "m.json")))
    monkeypatch.setattr("sys.argv", [
        "setup_rich_menu.py", "--image", str(tmp_path / "i.png"),
        "--json", str(tmp_path / "p.json")])
    tool.main()
    assert fake.default_id == "richmenu-old"
