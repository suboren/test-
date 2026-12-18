import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["ENV"] = "dev"
from fastapi.testclient import TestClient
import app.main as m
from app.main import app
c = TestClient(app)

def _replay(contract="TMF202612", td="2026-12-15", session="day"):
    return c.post("/replay", json={"contract": contract, "trade_date": td, "session": session}).json()
def _adv(r, n): return c.post(f"/replay/{r['id']}/advance", json={"n": n}).json()
def _ctl(r, a): return c.post(f"/replay/{r['id']}/control", json={"action": a}).json()

def test_dates_not_truncated_and_night_168():
    d = c.get("/dates").json()
    assert len(d) >= 62
    assert all(x["n"] == x["expected_n"] for x in d)
    assert not any(x["session"] == "night" and x["trade_date"] in
                   ("2026-11-07","2026-11-14","2026-11-21","2026-11-28","2026-12-05","2026-12-12") for x in d)

def test_latest_day_and_night():
    day = c.get("/latest").json()
    assert day["trade_date"] == "2026-12-18" and day["summary"]["close"] == 38751
    assert day["summary"]["change"] == 225 and day["summary"]["change_pct"] == 0.58
    night = c.get("/latest", params={"session": "night"}).json()
    assert night["summary"]["n_bars"] == 168
    assert night["bars"][0]["bar_end_utc"].endswith("T07:05:00+00:00")  # 15:05 Taipei
    assert night["bars"][-1]["bar_end_utc"].endswith("T21:00:00+00:00")  # 05:00 Taipei

def test_daily_rollover_flag():
    daily = c.get("/daily").json()["daily"]
    r = [x for x in daily if x["trade_date"] == "2026-12-17"][0]
    assert r["contract"] == "TMF202701" and r["rollover_from"] == "TMF202612"

def test_replay_observe_zero_trades():
    r = _adv(_replay(), 60)
    assert r["mode"] == "observe" and r["trades"] == []
    assert any(e["event"] == "SIGNAL_IGNORED" and e["reason"] == "MANUAL_STOP_NEW"
               for e in r["events"])

def test_replay_paper_known_answer():
    r = _replay(); r = _adv(r, 1); r = _ctl(r, "RESUME"); r = _adv(r, 59)
    assert len(r["trades"]) == 1
    t = r["trades"][0]
    assert t["entry_fill"] == "36197" and t["exit_fill"] == "36030"
    assert t["net_pnl"] == "1631"
    assert int(t["entry_tax"]) + int(t["exit_tax"]) == 14

def test_replay_stop_new_no_retroactive():
    r = _replay(); r = _adv(r, 1); r = _ctl(r, "RESUME")
    r = _adv(r, 20); r = _ctl(r, "STOP_NEW")      # cursor 21 = 10:30 bar
    r = _adv(r, 38); r = _ctl(r, "RESUME")        # cursor 59 = 13:40 bar
    r = _adv(r, 5)
    assert r["trades"] == []

def test_replay_flatten_halt():
    r = _replay(); r = _adv(r, 1); r = _ctl(r, "RESUME"); r = _adv(r, 25)
    assert r["position"] is not None
    r = _ctl(r, "FLATTEN_HALT"); r = _adv(r, 40)
    assert len(r["trades"]) == 1 and r["trades"][0]["exit_reason"] == "MANUAL_FLATTEN_HALT"
    assert r["halted"] is True

def test_replay_prefix_consistency_and_get():
    r = _replay(); r = _adv(r, 1); r = _ctl(r, "RESUME"); r30 = _adv(r, 29)
    r = _replay(); r = _adv(r, 1); r = _ctl(r, "RESUME"); rfull = _adv(r, 59)
    cut = r30["bars"][-1]["bar_end_utc"]
    assert r30["events"] == [e for e in rfull["events"] if e["bar_end_utc"] <= cut]
    again = c.get(f"/replay/{r30['id']}").json()
    assert again["cursor"] == 30 and again["events"] == r30["events"]

def test_replay_night_no_entries():
    r = _adv(_replay("TMF202701", "2026-12-18", "night"), 168)
    assert r["total_bars"] == 168 and r["trades"] == [] and r["night_observe_only"]

def test_replay_control_disabled_at_cursor0():
    r = _replay()
    assert c.post(f"/replay/{r['id']}/control", json={"action": "RESUME"}).status_code == 422

def test_backtest_sample_warning_and_metrics():
    b = c.post("/backtest", json={"date_from": "2026-11-06", "date_to": "2026-12-18",
                                  "split": "all"}).json()
    assert b["sample_warning"] and "31" in b["sample_warning"]
    s = b["summary"]
    # round-3 MTM daily-loss guard (limit 1500) changed results; old 13436 void
    assert s["total_net"] == "7937" and s["max_drawdown"] == "11966"
    assert s["profit_factor"] == "1.18" and len(s["drawdown_curve"]) == s["trades"]
    assert all(t["contract"] for t in b["trades"])

def test_backtest_split_chronological():
    b = c.post("/backtest", json={"date_from": "2026-11-06", "date_to": "2026-12-18",
                                  "split": "tune"}).json()
    assert b["dates_run"][-1] <= b["tune_range"][1] < b["validate_range"][0]

def test_data_quality_selfcheck():
    dq = c.get("/health/data-quality").json()
    assert dq["engine_selfcheck"] == {"ok": True, "expected_net": "1631", "got": "1631", "note": ""}
    assert dq["sessions"]["bad_count"] == [] and dq["sessions"]["weekend_night"] == []
    assert dq["sessions"]["has_1500_bar"] == []

def test_sb_pagination(monkeypatch):
    pages = {0: [{"i": i} for i in range(1000)], 1000: [{"i": 1000}]}
    monkeypatch.setattr(m, "SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setattr(m, "SUPABASE_KEY", "sb_secret_x")
    monkeypatch.setattr(m, "_sb_page", lambda path, params, offset, limit=1000: pages[offset])
    assert len(m._sb_all("bars")) == 1001

def test_normalize_repairs_raw_bugs():
    from jobs.repair_bars import normalize_bars
    raw = [
        {"contract": "TMF202612", "session": "night", "trade_date": "2026-12-12",
         "bar_end_utc": "2026-12-11T07:00:00+00:00", "open": 100, "high": 110,
         "low": 90, "close": 105, "volume": 10},
        {"contract": "TMF202612", "session": "night", "trade_date": "2026-12-12",
         "bar_end_utc": "2026-12-11T07:05:00+00:00", "open": 105, "high": 108,
         "low": 95, "close": 100, "volume": 5},
    ]
    out = normalize_bars(raw)
    assert len(out) == 1 and out[0]["trade_date"] == "2026-12-14"  # Sat -> Mon
    assert out[0]["open"] == 100 and out[0]["high"] == 110 and out[0]["volume"] == 15

def test_import_cut_friday_night_and_1500_tick(tmp_path):
    import csv, io, zipfile
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "jobs"))
    from import_bars import cut
    rows = [["20261218","TMF","202701","150000","38751","10","-","-"],
            ["20261218","TMF","202701","150100","38760","5","-","-"],
            ["20261219","TMF","202701","050000","38820","5","-","-"]]
    buf = io.StringIO(); w = csv.writer(buf)
    w.writerow(["d","p","e","t","pr","q","a","b"]); w.writerows(rows)
    zpath = tmp_path / "Daily_test.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("x.csv", buf.getvalue().encode("big5"))
    out = cut(str(zpath), "x")
    night = out[("TMF202701", "night", "2026-12-21")]  # Fri night -> Monday
    first = sorted(night)[0]
    assert first.strftime("%H:%M") == "15:05" and night[first][4] == 15
