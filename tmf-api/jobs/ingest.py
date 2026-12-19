#!/usr/bin/env python3
"""Scheduled TAIFEX ingest -> Supabase (round-3 item 3).

  python -m jobs.ingest --session day            # Mon-Fri 17:30 Taipei
  python -m jobs.ingest --session night          # Tue-Sat 06:00 Taipei
  python -m jobs.ingest --session both --days 30 # weekly backfill check

Idempotent upserts (bars PK contract,interval,bar_end_utc). Every run
writes one ingest_runs row per session: ok / holiday / partial / failed.
TAIFEX free files only keep ~30 trading days: if this job stops for
longer, that data is gone, so failures retry and notify (optional
NOTIFY_WEBHOOK_URL) instead of failing silently.
Env: SUPABASE_URL, SUPABASE_SECRET_KEY (Secret Manager in production).
"""
import argparse, hashlib, json, os, sys, time, urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from jobs.import_bars import cut, expected_ends, next_trading_day
from jobs.repair_bars import is_settlement

TAIPEI = timezone(timedelta(hours=8))
TAIFEX = "https://www.taifex.com.tw/file/taifex/Dailydownload/DailydownloadCSV/Daily_{:%Y_%m_%d}.zip"

def _headers(key, prefer=None):
    h = {"apikey": key, "Content-Type": "application/json"}
    if key.startswith("eyJ"):
        h["Authorization"] = "Bearer " + key
    if prefer:
        h["Prefer"] = prefer
    return h

def sb_post(table, rows, key, on_conflict=None, resolution="merge-duplicates"):
    url = os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1/" + table
    if on_conflict:
        url += "?on_conflict=" + on_conflict
    req = urllib.request.Request(
        url, data=json.dumps(rows).encode(), method="POST",
        headers=_headers(key, f"resolution={resolution},return=minimal"))
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status

def download(d, raw_dir):
    p = Path(raw_dir) / f"Daily_{d:%Y_%m_%d}.zip"
    if not p.exists():
        urllib.request.urlretrieve(TAIFEX.format(d), p)
    return p

def collect(session, target_date, raw_dir, do_download=True):
    """Return (bar_rows, gap_rows, contract, source_hash) for one session.
    target_date = trade_date. Night ticks live in two calendar files."""
    if session == "day":
        files = [target_date]
    else:
        prev = target_date - timedelta(days=1)
        while prev.weekday() >= 5:
            prev -= timedelta(days=1)
        files = [prev, prev + timedelta(days=1)]
    merged, hashes = {}, []
    for d in files:
        p = Path(raw_dir) / f"Daily_{d:%Y_%m_%d}.zip"
        if do_download and not p.exists():
            try:
                download(d, raw_dir)
            except Exception:
                continue  # holiday file may not exist; status decided below
        if not p.exists():
            continue
        hashes.append(hashlib.sha256(p.read_bytes()).hexdigest())
        for (contract, sess, td), agg in cut(p, p.stem).items():
            if sess == session and td == target_date.isoformat():
                merged.setdefault(contract, {}).update(agg)
    if not merged:
        return [], [], None, hashes[0] if hashes else None
    contract = max(merged, key=lambda c: sum(v[4] for v in merged[c].values()))
    agg = merged[contract]
    rows = [{"contract": contract, "interval": "5m", "session": session,
             "trade_date": target_date.isoformat(),
             "bar_end_utc": end.astimezone(timezone.utc).isoformat(),
             "open": o, "high": hi, "low": lo, "close": cl, "volume": v // 2,
             "source": "taifex_free_30d", "source_hash": hashes[0]}
            for end, (o, hi, lo, cl, v) in sorted(agg.items())]
    expected = expected_ends(session, target_date.isoformat())
    if session == "day" and is_settlement(target_date.isoformat(), contract):
        expected = expected[:57]
    gaps = [{"contract": contract, "trade_date": target_date.isoformat(),
             "session": session,
             "expected_bar_end_utc": e.astimezone(timezone.utc).isoformat()}
            for e in expected if e not in agg]
    return rows, gaps, contract, hashes[0]

def expected_n(session, target_date, contract):
    if session == "night":
        return 168
    return 57 if contract and is_settlement(target_date.isoformat(), contract) else 60

def run_once(session, target_date, raw_dir, dry_run=False):
    rows, gaps, contract, shash = collect(session, target_date, raw_dir,
                                          do_download=not dry_run)
    exp = expected_n(session, target_date, contract)
    if not rows:
        status = "holiday"
    elif len(rows) >= exp and not gaps:
        status = "ok"
    else:
        status = "partial"
    result = {"session": session, "trade_date": target_date.isoformat(),
              "contract": contract, "status": status,
              "bars_written": len(rows), "gaps": len(gaps),
              "ok": status in ("ok", "holiday"), "error": None,
              "source_file_hash": shash}
    if not dry_run:
        key = os.environ["SUPABASE_SECRET_KEY"]
        if rows:
            sb_post("bars", rows, key, "contract,interval,bar_end_utc")
        if gaps:
            sb_post("data_gaps", gaps, key, "contract,expected_bar_end_utc",
                    resolution="ignore-duplicates")
        sb_post("ingest_runs", [result], key)
    return result

def night_target(today):
    """Trade date of the night session that just ended (06:00 run).
    Tue-Fri morning: belongs to today. Saturday morning: Friday night
    belongs to next Monday. (Bug fixed 2026-12-19: main() derived the
    target from the last weekday, so Saturday re-ingested Friday's
    night session and never fetched Friday-night/Monday bars.)"""
    return today if today.weekday() < 5 else next_trading_day(today)

def notify(result):
    url = os.environ.get("NOTIFY_WEBHOOK_URL")
    if not url:
        return
    try:
        req = urllib.request.Request(
            url, data=json.dumps({"text": f"TMF ingest failed: {result}"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=10)
    except Exception:
        pass

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", choices=["day", "night", "both"], required=True)
    ap.add_argument("--date", help="trade_date YYYY-MM-DD (default: today Taipei;"
                    " night default = next trading day of yesterday's session)")
    ap.add_argument("--days", type=int, default=1, help="backfill last N weekdays")
    ap.add_argument("--raw-dir", default=str(ROOT / "raw"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--attempts", type=int, default=3)
    ap.add_argument("--retry-delay-sec", type=int, default=1800)
    a = ap.parse_args()
    Path(a.raw_dir).mkdir(parents=True, exist_ok=True)
    today = datetime.now(TAIPEI).date()
    sessions = ["day", "night"] if a.session == "both" else [a.session]
    dates = []
    d = date.fromisoformat(a.date) if a.date else today
    while len(dates) < a.days:
        if d.weekday() < 5:
            dates.append(d)
        d -= timedelta(days=1)
    failed = False
    for session in sessions:
        for td in dates:
            target = td
            if session == "night" and not a.date and a.days == 1:
                target = night_target(today)
            last_err = None
            for attempt in range(a.attempts):
                try:
                    r = run_once(session, target, a.raw_dir, a.dry_run)
                    print(json.dumps(r, ensure_ascii=False))
                    last_err = None
                    break
                except Exception as e:
                    last_err = e
                    if attempt + 1 < a.attempts:
                        time.sleep(a.retry_delay_sec)
            if last_err is not None:
                failed = True
                result = {"session": session, "trade_date": target.isoformat(),
                          "contract": None, "status": "failed", "bars_written": 0,
                          "gaps": 0, "ok": False, "error": str(last_err)[:500],
                          "source_file_hash": None}
                print(json.dumps(result, ensure_ascii=False))
                if not a.dry_run:
                    try:
                        sb_post("ingest_runs", [result],
                                os.environ["SUPABASE_SECRET_KEY"])
                    except Exception:
                        pass
                notify(result)
    sys.exit(1 if failed else 0)

if __name__ == "__main__":
    main()
