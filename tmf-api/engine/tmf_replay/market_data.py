from __future__ import annotations
import csv, re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo
from .config import InputError

TAIPEI = ZoneInfo("Asia/Taipei")

@dataclass(frozen=True)
class Bar:
    contract: str
    interval: str
    bar_end_utc: datetime
    open: Decimal; high: Decimal; low: Decimal; close: Decimal
    volume: int | None

    @property
    def key(self):
        return (self.contract, self.interval, self.bar_end_utc)
    @property
    def bar_end_taipei(self):
        return self.bar_end_utc.astimezone(TAIPEI)

@dataclass(frozen=True)
class Signal:
    contract: str
    signal_bar_end_utc: datetime
    action: str
    stop_price: Decimal | None
    target_price: Decimal | None

def parse_time(s: str) -> datetime:
    s = (s or "").strip()
    if not s:
        raise ValueError("empty time")
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("time must include timezone")
    return dt.astimezone(timezone.utc)

def _dec(s, field):
    try:
        v = Decimal(str(s).strip())
    except (InvalidOperation, AttributeError):
        raise ValueError(f"bad {field}: {s!r}")
    if not v.is_finite():
        raise ValueError(f"non-finite {field}")
    return v

def load_bars(path: str, tick_size: Decimal) -> tuple[list[Bar], int]:
    """Returns (bars sorted, duplicate_count). Raises InputError listing lines."""
    p = Path(path)
    if not p.exists():
        raise InputError(f"bars file not found: {path}")
    rows = list(csv.DictReader(p.read_text(encoding="utf-8-sig").splitlines()))
    required = {"contract", "interval", "bar_end", "open", "high", "low", "close"}
    errors, seen, dups = [], {}, 0
    if rows and not required.issubset(rows[0].keys()):
        raise InputError(f"bars CSV missing columns: {sorted(required - set(rows[0].keys()))}")
    for i, r in enumerate(rows, start=2):
        try:
            contract = (r.get("contract") or "").strip()
            if not re.fullmatch(r"TMF\d{6}", contract):
                raise ValueError(f"contract must be actual month like TMF202612, got {contract!r}")
            interval = (r.get("interval") or "").strip()
            if interval != "5m":
                raise ValueError(f"interval must be 5m, got {interval!r}")
            end = parse_time(r.get("bar_end") or "")
            o, h, l, c = (_dec(r[k], k) for k in ("open", "high", "low", "close"))
            for name, v in (("open", o), ("high", h), ("low", l), ("close", c)):
                if v <= 0:
                    raise ValueError(f"{name} must be positive")
                if v % tick_size != 0:
                    raise ValueError(f"{name} not multiple of tick {tick_size}")
            if not (l <= min(o, c) <= max(o, c) <= h):
                raise ValueError("OHLC relation invalid")
            vol_raw = (r.get("volume") or "").strip()
            vol = None
            if vol_raw:
                if not re.fullmatch(r"\d+", vol_raw):
                    raise ValueError("volume must be non-negative integer")
                vol = int(vol_raw)
            bar = Bar(contract, interval, end, o, h, l, c, vol)
        except Exception as e:
            errors.append(f"line {i}: {e}")
            continue
        if bar.key in seen:
            if seen[bar.key] == bar:
                dups += 1
            else:
                errors.append(f"line {i}: same key different OHLCV {bar.key}")
            continue
        seen[bar.key] = bar
    if errors:
        raise InputError("bars import rejected:\n" + "\n".join(errors))
    return sorted(seen.values(), key=lambda b: (b.bar_end_utc, b.contract)), dups

def load_signals(path: str | None) -> dict[tuple[str, datetime], Signal]:
    if not path:
        return {}
    p = Path(path)
    if not p.exists():
        raise InputError(f"signals file not found: {path}")
    rows = list(csv.DictReader(p.read_text(encoding="utf-8-sig").splitlines()))
    out, errors = {}, []
    for i, r in enumerate(rows, start=2):
        try:
            contract = (r.get("contract") or "").strip()
            end = parse_time(r.get("signal_bar_end") or "")
            action = (r.get("action") or "").strip().upper()
            if action not in {"ENTER_LONG", "ENTER_SHORT", "EXIT", "HOLD"}:
                raise ValueError(f"bad action {action!r}")
            stop = _dec(r["stop_price"], "stop_price") if (r.get("stop_price") or "").strip() else None
            target = _dec(r["target_price"], "target_price") if (r.get("target_price") or "").strip() else None
            sig = Signal(contract, end, action, stop, target)
        except Exception as e:
            errors.append(f"line {i}: {e}"); continue
        k = (contract, end)
        if k in out:
            errors.append(f"line {i}: duplicate signal for bar {k}")
        else:
            out[k] = sig
    if errors:
        raise InputError("signals import rejected:\n" + "\n".join(errors))
    return out
