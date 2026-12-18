from __future__ import annotations
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from .config import InputError
from .market_data import TAIPEI

CALENDAR_VERSION = "calendar-csv/1"

@dataclass(frozen=True)
class Session:
    trade_date: date
    contract: str
    open_t: time; close_t: time; allow_entry_until: time; liquidation_at: time

    def dt(self, t: time) -> datetime:
        return datetime.combine(self.trade_date, t, tzinfo=TAIPEI)
    def expected_bar_ends(self) -> list[datetime]:
        out, cur = [], self.dt(self.open_t) + timedelta(minutes=5)
        end = self.dt(self.close_t)
        while cur <= end:
            out.append(cur); cur += timedelta(minutes=5)
        return out

def _time(s):
    return time.fromisoformat((s or "").strip())

def load_calendar(path: str) -> dict[tuple[date, str], Session]:
    p = Path(path)
    if not p.exists():
        raise InputError(f"calendar file not found: {path}")
    rows = list(csv.DictReader(p.read_text(encoding="utf-8-sig").splitlines()))
    out = {}
    for i, r in enumerate(rows, start=2):
        try:
            s = Session(date.fromisoformat((r["trade_date"] or "").strip()),
                        (r["contract"] or "").strip(),
                        _time(r["session_open"]), _time(r["session_close"]),
                        _time(r["allow_entry_until"]), _time(r["liquidation_at"]))
        except Exception as e:
            raise InputError(f"calendar line {i}: {e}")
        if not (s.open_t < s.allow_entry_until <= s.liquidation_at < s.close_t):
            raise InputError(f"calendar line {i}: require open < allow_entry_until <= liquidation_at < close")
        k = (s.trade_date, s.contract)
        if k in out:
            raise InputError(f"calendar line {i}: duplicate {k}")
        out[k] = s
    if not out:
        raise InputError("calendar empty: no default session is assumed")
    return out
