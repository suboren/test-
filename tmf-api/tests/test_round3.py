import os, re, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["ENV"] = "dev"
from fastapi.testclient import TestClient
import app.auth as auth
import app.main as m
from app.main import app
c = TestClient(app)

def setup_function():
    auth._hits.clear()

def teardown_function():
    auth._hits.clear()
    os.environ.pop("AUTH_REQUIRED", None)
    os.environ.pop("OWNER_USER_IDS", None)

def test_write_requires_login_when_enabled(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "1")
    monkeypatch.setenv("OWNER_USER_IDS", "owner-1")
    r = c.post("/backtest", json={"date_from": "2026-12-15", "date_to": "2026-12-15"})
    assert r.status_code == 401
    r = c.post("/replay", json={"contract": "TMF202612", "trade_date": "2026-12-15"})
    assert r.status_code == 401
    # reads stay public
    assert c.get("/health").json()["auth"] == "enabled"
    assert c.get("/latest").status_code == 200

def test_other_account_forbidden_owner_ok(monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "1")
    monkeypatch.setenv("OWNER_USER_IDS", "owner-1")
    monkeypatch.setattr(auth, "verify_token",
                        lambda tok: {"id": "owner-1" if tok == "good" else "someone-else"})
    body = {"contract": "TMF202612", "trade_date": "2026-12-15"}
    r = c.post("/replay", json=body, headers={"Authorization": "Bearer bad"})
    assert r.status_code == 403
    r = c.post("/replay", json=body, headers={"Authorization": "Bearer good"})
    assert r.status_code == 200
    rid = r.json()["id"]
    # non-owner read -> 403 (require_owner runs before owner check)
    monkeypatch.setattr(auth, "verify_token", lambda tok: {"id": "someone-else"})
    assert c.get(f"/replay/{rid}", headers={"Authorization": "Bearer x"}).status_code == 403
    monkeypatch.setattr(auth, "verify_token", lambda tok: {"id": "owner-1"})
    assert c.get(f"/replay/{rid}", headers={"Authorization": "Bearer x"}).status_code == 200

def test_backtest_rate_limit_429():
    body = {"date_from": "2026-12-15", "date_to": "2026-12-15", "split": "all"}
    codes = [c.post("/backtest", json=body).status_code for _ in range(6)]
    assert codes[:5] == [200] * 5 and codes[5] == 429

def test_duplicate_control_409():
    r = c.post("/replay", json={"contract": "TMF202612", "trade_date": "2026-12-15"}).json()
    r = c.post(f"/replay/{r['id']}/advance", json={"n": 1}).json()
    # STOP_NEW while observe -> 409
    assert c.post(f"/replay/{r['id']}/control", json={"action": "STOP_NEW"}).status_code == 409
    r = c.post(f"/replay/{r['id']}/control", json={"action": "RESUME"}).json()
    # RESUME while paper -> 409
    assert c.post(f"/replay/{r['id']}/control", json={"action": "RESUME"}).status_code == 409
    r = c.post(f"/replay/{r['id']}/control", json={"action": "FLATTEN_HALT"}).json()
    assert c.post(f"/replay/{r['id']}/control", json={"action": "RESUME"}).status_code == 409

def test_backtest_auto_stop_option():
    b = c.post("/backtest", json={"date_from": "2026-11-06", "date_to": "2026-12-18",
                                  "split": "all", "auto_stop": True}).json()
    assert b["summary"]["total_net"] == "19767"
    assert all(int(d["net"]) >= -1500 for d in b["daily"])

def test_no_service_key_value_in_repo():
    root = os.path.join(os.path.dirname(__file__), "..")
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".venv", "__pycache__", "raw")]
        for f in files:
            if f.endswith((".py", ".js", ".html", ".yml", ".md", ".sql")):
                text = open(os.path.join(dirpath, f), encoding="utf-8", errors="ignore").read()
                assert not re.search(r"sb_(secret|publishable)_[A-Za-z0-9_-]{20,}", text), f

def test_ingest_collect_day_and_holiday(tmp_path):
    import csv, io, zipfile
    from datetime import date
    from jobs.ingest import collect, run_once
    rows = [["20261218","TMF","202701","084500","38700","10","-","-"],
            ["20261218","TMF","202701","134500","38751","10","-","-"]]
    buf = io.StringIO(); w = csv.writer(buf)
    w.writerow(["d","p","e","t","pr","q","a","b"]); w.writerows(rows)
    with zipfile.ZipFile(tmp_path / "Daily_2026_12_18.zip", "w") as z:
        z.writestr("x.csv", buf.getvalue().encode("big5"))
    bars, gaps, contract, _ = collect("day", date(2026,12,18), tmp_path, do_download=False)
    assert contract == "TMF202701" and len(bars) == 2 and len(gaps) == 58
    r = run_once("day", date(2026,12,18), tmp_path, dry_run=True)
    assert r["status"] == "partial" and r["bars_written"] == 2
    r = run_once("day", date(2026,12,17), tmp_path, dry_run=True)
    assert r["status"] == "holiday" and r["ok"] is True

def test_night_ingest_target_saturday_is_monday():
    from datetime import date
    from jobs.ingest import night_target
    assert night_target(date(2026, 12, 18)) == date(2026, 12, 18)  # Fri 06:00 -> Fri
    assert night_target(date(2026, 12, 19)) == date(2026, 12, 21)  # Sat 06:00 -> Mon
    assert night_target(date(2026, 12, 22)) == date(2026, 12, 22)  # Tue 06:00 -> Tue
