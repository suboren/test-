import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["ENV"] = "dev"
from fastapi.testclient import TestClient
from app.main import app, allowed_origins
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
