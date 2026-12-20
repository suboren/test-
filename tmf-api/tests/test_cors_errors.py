import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pytest
from fastapi import FastAPI, HTTPException, Header
from fastapi.testclient import TestClient
from app.cors_errors import install_cors_and_errors, check_required_env

ORIGIN = "https://suboren.github.io"


def make_app():
    app = FastAPI()
    install_cors_and_errors(app, [ORIGIN])

    @app.post("/replay")
    def create(authorization: str = Header(default="")):
        if not authorization.startswith("Bearer "):
            raise HTTPException(401, "請先登入")
        return {"id": "abc"}

    @app.post("/boom")
    def boom():
        raise RuntimeError("supabase get_user failed")

    @app.get("/health")
    def health():
        return {"status": "ok"}
    return app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)
    return TestClient(make_app(), raise_server_exceptions=False)


def test_preflight_allows_authorization(client):           # 修正 A
    r = client.options("/replay", headers={
        "Origin": ORIGIN, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type"})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == ORIGIN
    allowed = r.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed and "content-type" in allowed


def test_preflight_rejects_other_origin(client):
    r = client.options("/replay", headers={
        "Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization"})
    assert "access-control-allow-origin" not in r.headers


def test_authorized_post_has_cors(client):
    r = client.post("/replay", json={}, headers={"Origin": ORIGIN, "Authorization": "Bearer x"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == ORIGIN


def test_401_has_cors_so_browser_can_read_it(client):
    r = client.post("/replay", json={}, headers={"Origin": ORIGIN})
    assert r.status_code == 401 and r.headers["access-control-allow-origin"] == ORIGIN
    assert r.json()["detail"] == "請先登入"


def test_500_has_cors_and_json(client):                     # 修正 B
    r = client.post("/boom", json={}, headers={"Origin": ORIGIN, "Authorization": "Bearer x"})
    assert r.status_code == 500
    assert r.headers.get("access-control-allow-origin") == ORIGIN
    body = r.json()
    assert body["detail"] == "伺服器錯誤，請稍後再試" and len(body["error_id"]) == 8
    assert "supabase" not in r.text                          # 不洩漏內部錯誤細節


def test_500_without_allowed_origin_has_no_cors(client):
    r = client.post("/boom", json={}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 500 and "access-control-allow-origin" not in r.headers


def test_env_origins_and_wildcard_rejected(monkeypatch):
    monkeypatch.setenv("ALLOWED_ORIGINS", "https://a.example, https://b.example/")
    assert install_cors_and_errors(FastAPI()) == ["https://a.example", "https://b.example"]
    monkeypatch.setenv("ALLOWED_ORIGINS", "*")
    with pytest.raises(ValueError):
        install_cors_and_errors(FastAPI())


def test_missing_env_reported(monkeypatch):
    for n in ("SUPABASE_URL", "SUPABASE_SECRET_KEY", "OWNER_USER_IDS"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    assert check_required_env() == ["SUPABASE_SECRET_KEY", "OWNER_USER_IDS"]


def test_real_app_preflight_allows_authorization(monkeypatch):
    """tmf-api 本體：登入後 POST /replay 的預檢要通過（原本回 400 Disallowed CORS headers）。"""
    import os
    os.environ.setdefault("ENV", "dev")
    from app.main import app as real_app
    c = TestClient(real_app)
    r = c.options("/replay", headers={
        "Origin": ORIGIN, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization,content-type"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == ORIGIN
