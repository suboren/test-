#!/usr/bin/env python3
"""Import TAIFEX tick zips -> 5m bars (day+night) into SQLite (local) or Postgres (DATABASE_URL).
Night session 15:00-05:00 (168 bars, first ends 15:05) belongs to next trading day. Gaps recorded, never filled.
Usage: python jobs/import_bars.py --raw-dir DIR [--download] [--days 30]
Download: TAIFEX Daily_YYYY_MM_DD.zip (free, last ~30 trading days)."""
import argparse, csv, hashlib, io, os, sqlite3, sys, urllib.request, zipfile
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parent.parent
TAIPEI = timezone(timedelta(hours=8))

def next_trading_day(d):
    """Next weekday (Mon-Fri). Holiday calendar unknown: a holiday Monday would
    still be flagged by data-quality checks rather than silently assumed."""
    d = d + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d

def prev_weekday(d):
    d = d - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d

def bar_end_min(t):
    hh, mm, ss = int(t[:2]), int(t[2:4]), int(t[4:])
    mins = hh*60+mm
    if ss == 0 and mins % 5 == 0 and mins: return mins
    return (mins//5+1)*5

def cut(zpath, cal_day):
    """Return {(contract,session,trade_date): {end_dt:[o,h,l,c,v]}}"""
    out = {}
    with zipfile.ZipFile(zpath) as z:
        with z.open(z.namelist()[0]) as f:
            rdr = csv.reader(io.TextIOWrapper(f, encoding="big5", errors="strict", newline=""))
            next(rdr)
            rows = [r for r in rdr if len(r) >= 8 and r[1].strip() == "TMF"
                    and "/" not in r[2] and r[6].strip() == "-" and r[7].strip() == "-"]
    if not rows: return out
    # near month = expiry with max volume that day
    from collections import Counter
    exp = Counter(r[2].strip() for r in rows).most_common(1)[0][0]
    contract = "TMF" + exp
    for r in rows:
        if r[2].strip() != exp: continue
        d = r[0].strip(); t = r[3].strip().zfill(6)
        day = datetime.strptime(d, "%Y%m%d").date()
        if "084500" <= t <= "134500":
            session, trade_date = "day", day
        elif t >= "150000":
            # Evening session belongs to the NEXT trading day (Fri -> Mon).
            session, trade_date = "night", next_trading_day(day)
        elif t <= "050000":
            # Early-morning tail: session started the previous calendar day
            # (Sat 00:00-05:00 is Friday night -> Monday trade_date).
            session, trade_date = "night", next_trading_day(day - timedelta(days=1))
        else:
            continue
        end_min = bar_end_min(t)
        end_dt = datetime(day.year, day.month, day.day, tzinfo=TAIPEI) + timedelta(minutes=end_min)
        if t == "084500": end_dt = datetime(day.year, day.month, day.day, 8, 50, tzinfo=TAIPEI)
        if t == "150000": end_dt = datetime(day.year, day.month, day.day, 15, 5, tzinfo=TAIPEI)
        price, qty = int(r[4]), int(r[5])
        agg = out.setdefault((contract, session, trade_date.isoformat()), OrderedDict())
        a = agg.setdefault(end_dt, [price, price, price, price, 0])
        a[1] = max(a[1], price); a[2] = min(a[2], price); a[3] = price; a[4] += qty
    return out

def expected_ends(session, trade_date):
    d = datetime.strptime(trade_date, "%Y-%m-%d").date()
    if session == "day":
        start = datetime(d.year, d.month, d.day, 8, 50, tzinfo=TAIPEI); n = 60
    else:
        prev = prev_weekday(d)  # Monday trade_date -> Friday 15:05 first bar
        start = datetime(prev.year, prev.month, prev.day, 15, 5, tzinfo=TAIPEI); n = 168
    return [start + timedelta(minutes=5*i) for i in range(n)]

def init_sqlite(path):
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE IF NOT EXISTS bars(contract TEXT,interval TEXT DEFAULT '5m',session TEXT,
      trade_date TEXT,bar_end_utc TEXT,open REAL,high REAL,low REAL,close REAL,volume INTEGER,
      source TEXT,source_hash TEXT,PRIMARY KEY(contract,interval,bar_end_utc));
    CREATE TABLE IF NOT EXISTS data_gaps(contract TEXT,trade_date TEXT,session TEXT,
      expected_bar_end_utc TEXT,PRIMARY KEY(contract,expected_bar_end_utc));""")
    return c

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--raw-dir", default=str(ROOT/"raw"))
    ap.add_argument("--download", action="store_true"); ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--db", default=os.environ.get("TMF_DB_PATH", str(ROOT/"data.sqlite")))
    a = ap.parse_args(); raw = Path(a.raw_dir); raw.mkdir(parents=True, exist_ok=True)
    if a.download:
        for i in range(a.days + 15):
            d = date.today() - timedelta(days=i)
            if d.weekday() >= 5: continue
            name = f"Daily_{d:%Y_%m_%d}.zip"; p = raw/name
            if p.exists(): continue
            try:
                urllib.request.urlretrieve(
                    f"https://www.taifex.com.tw/file/taifex/Dailydownload/DailydownloadCSV/{name}", p)
                print("downloaded", name)
            except Exception as e:
                print("skip", name, e); p.unlink(missing_ok=True)
    conn = init_sqlite(a.db); total = gaps = 0
    for zpath in sorted(raw.glob("Daily_*.zip")):
        h = hashlib.sha256(zpath.read_bytes()).hexdigest()
        for (contract, session, td), agg in cut(zpath, zpath.stem).items():
            for end_dt, (o, hi, lo, cl, v) in agg.items():
                conn.execute("INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (contract, "5m", session, td, end_dt.astimezone(timezone.utc).isoformat(),
                     o, hi, lo, cl, v//2, "taifex_free_30d", h)); total += 1
            for exp_end in expected_ends(session, td):
                if exp_end not in agg:
                    conn.execute("INSERT OR IGNORE INTO data_gaps VALUES (?,?,?,?)",
                        (contract, td, session, exp_end.astimezone(timezone.utc).isoformat())); gaps += 1
    conn.commit()
    print(f"bars upserted={total} gaps recorded={gaps} db={a.db}")
    for r in conn.execute("SELECT trade_date,session,contract,COUNT(*) FROM bars GROUP BY 1,2,3 ORDER BY 1,2"):
        print(r)

if __name__ == "__main__": main()
