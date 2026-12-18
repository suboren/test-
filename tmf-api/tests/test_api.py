import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["ENV"] = "dev"
from fastapi.testclient import TestClient
from app.main import app, allowed_origins, _sb_headers
c = TestClient(app)

def test_health():
    r = c.get("/health"); assert r.status_code == 200 and r.json()["bars"] > 0

def test_dates_and_bars_real():
    dates = c.get("/dates").json(); assert dates
    d = [x for x in dates if x["session"] == "day"][-1]
    r = c.get("/bars", params={"contract": d["contract"], "trade_date": d["trade_date"], "session": "day"}).json()
    assert len(r["bars"]) == d["n"] and r["bars"][0]["close"] > 0

def test_cors_whitelist():
    assert "*" not in allowed_origins()
    ok = c.get("/health", headers={"Origin": "https://suboren.github.io"})
    assert ok.headers.get("access-control-allow-origin") == "https://suboren.github.io"
    bad = c.get("/health", headers={"Origin": "https://evil.example.com"})
    assert bad.headers.get("access-control-allow-origin") is None

def test_sb_headers_new_key_apikey_only():
    for k in ("sb_secret_x", "sb_publishable_x"):
        h = _sb_headers(k)
        assert h["apikey"] == k and "Authorization" not in h

def test_sb_headers_legacy_jwt_both():
    h = _sb_headers("eyJhbGciOiJIUzI1NiJ9.payload.sig")
    assert h["Authorization"].startswith("Bearer eyJ")

def test_bars_empty_supabase_falls_back_to_seed(monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "_sb", lambda path, params=None: ([], ""))
    dates = c.get("/dates").json()
    d = [x for x in dates if x["session"] == "day"][-1]
    r = c.get("/bars", params={"contract": d["contract"], "trade_date": d["trade_date"], "session": "day"}).json()
    assert r["data_source"] == "seed" and len(r["bars"]) == d["n"]
