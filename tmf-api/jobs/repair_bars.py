#!/usr/bin/env python3
"""Repair known data bugs in a bars list (also used by API read path):
1. 15:00 night bar merged into 15:05 (open from 15:00, hi/lo extremes,
   close from 15:05, volume summed) -> night 169 -> 168 bars.
2. Night trade_date on Sat/Sun moved to next Monday.
3. Settlement-day (3rd Wed, expiring contract) false data_gaps after 13:30 dropped.
Never fabricates prices: merging only combines existing bars."""
from datetime import datetime, timedelta, timezone
TAIPEI = timezone(timedelta(hours=8))

def _tp(iso): return datetime.fromisoformat(iso.replace("Z","+00:00")).astimezone(TAIPEI)
def is_settlement(trade_date, contract):
    d = datetime.strptime(str(trade_date)[:10], "%Y-%m-%d").date()
    return (d.weekday() == 2 and 15 <= d.day <= 21
            and contract == f"TMF{d:%Y%m}")

def normalize_bars(bars):
    by_key = {}
    for b in bars:
        b = dict(b); b["trade_date"] = str(b["trade_date"])[:10]
        if b["session"] == "night":
            d = datetime.strptime(b["trade_date"], "%Y-%m-%d").date()
            while d.weekday() >= 5: d += timedelta(days=1)
            b["trade_date"] = d.isoformat()
        by_key[(b["contract"], b["bar_end_utc"])] = b
    # merge 15:00 into 15:05
    for (contract, end), b in list(by_key.items()):
        if b["session"] == "night" and _tp(end).strftime("%H:%M") == "15:00":
            target_end = (datetime.fromisoformat(end.replace("Z","+00:00"))
                          + timedelta(minutes=5)).astimezone(timezone.utc).isoformat()
            t = by_key.get((contract, target_end))
            if t is not None:
                t["open"] = b["open"]
                t["high"] = max(float(t["high"]), float(b["high"]))
                t["low"] = min(float(t["low"]), float(b["low"]))
                t["volume"] = (t.get("volume") or 0) + (b.get("volume") or 0)
                del by_key[(contract, end)]
            else:
                # No 15:05 bar exists: relabel 15:00 bar as 15:05 (same trades,
                # correct bar-end label; no price invented).
                b["bar_end_utc"] = target_end
                by_key[(contract, target_end)] = b; del by_key[(contract, end)]
    return sorted(by_key.values(), key=lambda x: (x["bar_end_utc"], x["contract"]))

def normalize_gaps(gaps):
    out = []
    for g in gaps:
        g = dict(g); g["trade_date"] = str(g["trade_date"])[:10]
        if g["session"] == "night":
            d = datetime.strptime(g["trade_date"], "%Y-%m-%d").date()
            while d.weekday() >= 5: d += timedelta(days=1)
            g["trade_date"] = d.isoformat()
            if _tp(g["expected_bar_end_utc"]).strftime("%H:%M") == "15:00":
                continue
        if (g["session"] == "day" and is_settlement(g["trade_date"], g["contract"])
                and _tp(g["expected_bar_end_utc"]).strftime("%H:%M") > "13:30"):
            continue
        out.append(g)
    return out

if __name__ == "__main__":
    import json, sys
    src, dst = sys.argv[1], sys.argv[2]
    data = json.load(open(src))
    bars, gaps = normalize_bars(data["bars"]), normalize_gaps(data.get("data_gaps", []))
    json.dump({"bars": bars, "data_gaps": gaps}, open(dst, "w"))
    print(f"bars {len(data['bars'])}->{len(bars)} gaps {len(data.get('data_gaps',[]))}->{len(gaps)}")
