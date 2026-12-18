from __future__ import annotations
from decimal import Decimal
from .config import Config

def entry_block_reason(cfg: Config, entries_today: int, realized_net_today: Decimal,
                       data_anomaly_today: bool, consecutive_losses: int = 0) -> str | None:
    """Only blocks NEW entries; exits are never checked here."""
    if data_anomaly_today:
        return "DATA_ANOMALY_LOCK"
    if cfg.max_consecutive_losses and consecutive_losses >= cfg.max_consecutive_losses:
        return "MAX_CONSECUTIVE_LOSSES"
    if entries_today >= cfg.max_entries_per_day:
        return "MAX_ENTRIES_PER_DAY"
    if cfg.max_daily_net_loss > 0 and realized_net_today <= -cfg.max_daily_net_loss:
        return "MAX_DAILY_NET_LOSS"
    return None
