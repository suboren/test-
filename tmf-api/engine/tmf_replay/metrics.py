from __future__ import annotations
from decimal import Decimal

def _net(t):
    v = t["net_pnl"] if isinstance(t, dict) else t
    return Decimal(str(v))

def summarize(trades, sample_days: int | None = None):
    nets = [_net(t) for t in trades]
    equity, curve, peak, max_dd = Decimal(0), [], Decimal(0), Decimal(0)
    streak = max_streak = wins = 0
    for n in nets:
        equity += n; curve.append(str(equity))
        peak = max(peak, equity); max_dd = max(max_dd, peak - equity)
        if n > 0:
            wins += 1; streak = 0
        elif n < 0:
            streak += 1; max_streak = max(max_streak, streak)
    gains = [n for n in nets if n > 0]; losses = [n for n in nets if n < 0]
    days = sample_days
    if days is None and trades and isinstance(trades[0], dict):
        days = len({t.get("trade_date") for t in trades})
    dd_series, dd_duration = drawdown_series(nets)
    pf = profit_factor(nets)
    total_net = sum(nets, Decimal(0))
    costs = None
    if trades and isinstance(trades[0], dict) and "entry_fee" in trades[0]:
        costs = sum((Decimal(str(t.get("entry_fee",0)))+Decimal(str(t.get("exit_fee",0)))
                     +Decimal(str(t.get("entry_tax",0)))+Decimal(str(t.get("exit_tax",0)))
                     for t in trades), Decimal(0))
    gross = (total_net + costs) if costs is not None else None
    return {
        "drawdown_curve": [str(x) for x in dd_series],
        "max_drawdown_duration_trades": dd_duration,
        "profit_factor": str(pf) if pf is not None else None,
        "expectancy": str(total_net/len(nets)) if nets else "0",
        "drawdown_net_ratio": str(max_dd/total_net) if total_net > 0 else None,
        "total_costs": str(costs) if costs is not None else None,
        "cost_ratio": str(costs/gross) if costs is not None and gross and gross > 0 else None,
        "trades": len(nets), "total_net": str(total_net),
        "win_rate": (wins / len(nets)) if nets else 0.0,
        "avg_win": str(sum(gains, Decimal(0)) / len(gains)) if gains else "0",
        "avg_loss": str(sum(losses, Decimal(0)) / len(losses)) if losses else "0",
        "max_drawdown": str(max_dd), "max_drawdown_recovered": equity >= peak, "max_consecutive_losses": max_streak,
        "equity_curve": curve, "sample_days": days or 0,
        "sufficient_sample": bool(days and days >= 60),
    }

def time_split(dates, ratio: float = 0.7):
    """Chronological split: first ratio tune, rest validate. Never random."""
    ds = sorted(dates)
    cut = int(len(ds) * ratio)
    return ds[:cut], ds[cut:]

def drawdown_series(nets):
    """Return (drawdown after each trade, longest drawdown duration in trades).
    Example +100,-50,-30,+200 -> [0,50,80,0], duration 3."""
    nets=[_net(n) for n in nets]
    equity, peak, out = Decimal("0"), Decimal("0"), []
    peak_idx, max_len, cur_start = -1, 0, None
    for i, n in enumerate(nets):
        equity += n
        if equity >= peak:
            if cur_start is not None:
                max_len = max(max_len, i - cur_start); cur_start = None
            peak, peak_idx = equity, i
        elif cur_start is None:
            cur_start = peak_idx
        out.append(peak - equity)
    if cur_start is not None:
        max_len = max(max_len, len(nets) - 1 - cur_start)
    return out, max_len

def profit_factor(nets):
    nets=[_net(n) for n in nets]
    win = sum((n for n in nets if n > 0), Decimal("0"))
    loss = -sum((n for n in nets if n < 0), Decimal("0"))
    return None if loss == 0 else (win / loss).quantize(Decimal("0.01"))
