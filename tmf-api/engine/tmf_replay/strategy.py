from __future__ import annotations
from dataclasses import dataclass
from datetime import time
from decimal import Decimal
from .market_data import Bar, Signal

@dataclass
class DayDirectionParams:
    decision_time: time = time(10, 45)
    exit_time: time = time(13, 0)
    window_bars: int = 12
    neutral_band: Decimal = Decimal("0.005")
    stop_points: Decimal | None = None
    target_points: Decimal | None = None

def day_direction_signals(bars: list[Bar], params: DayDirectionParams | None = None):
    """10:45 direction vs day open; narrow window or equal close => neutral.
    Only bars up to decision bar are used (no lookahead)."""
    p = params or DayDirectionParams()
    signals = {}
    by_day: dict = {}
    for b in bars:
        by_day.setdefault((b.bar_end_taipei.date(), b.contract), []).append(b)
    for (day, contract), day_bars in by_day.items():
        day_bars = sorted(day_bars, key=lambda b: b.bar_end_utc)
        dec_idx = next((i for i, b in enumerate(day_bars)
                        if b.bar_end_taipei.time() == p.decision_time), None)
        if dec_idx is None:
            continue
        dec = day_bars[dec_idx]
        window = day_bars[max(0, dec_idx - p.window_bars + 1):dec_idx + 1]
        hi = max(b.high for b in window); lo = min(b.low for b in window)
        day_open = day_bars[0].open
        if dec.close == day_open or (dec.close and (hi - lo) / dec.close <= p.neutral_band):
            continue  # neutral
        direction = 1 if dec.close > day_open else -1
        stop = target = None
        if p.stop_points is not None:
            stop = dec.close - direction * p.stop_points
        if p.target_points is not None:
            target = dec.close + direction * p.target_points
        signals[(contract, dec.bar_end_utc)] = Signal(
            contract, dec.bar_end_utc,
            "ENTER_LONG" if direction == 1 else "ENTER_SHORT", stop, target)
        exit_bar = next((b for b in day_bars if b.bar_end_taipei.time() == p.exit_time), None)
        if exit_bar is not None:
            signals[(contract, exit_bar.bar_end_utc)] = Signal(
                contract, exit_bar.bar_end_utc, "EXIT", None, None)
    return signals
