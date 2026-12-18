from __future__ import annotations
import tomllib
from dataclasses import dataclass, asdict
from decimal import Decimal
from pathlib import Path

class InputError(Exception):
    pass

@dataclass
class Config:
    multiplier: Decimal = Decimal("10")
    tick_size: Decimal = Decimal("1")
    slippage_points: Decimal = Decimal("1")
    entry_fee: Decimal = Decimal("12")
    exit_fee: Decimal = Decimal("13")
    entry_tax: Decimal = Decimal("0")  # extra fixed surcharge
    exit_tax: Decimal = Decimal("0")
    tax_rate: Decimal = Decimal("0.00002")
    max_consecutive_losses: int = 0  # 0=disabled
    max_entries_per_day: int = 5
    max_daily_net_loss: Decimal = Decimal("1500")  # 0=disabled
    daily_loss_mtm_guard: bool = True   # 1-A: MTM daily loss -> flatten next open
    auto_stop_from_daily_loss: bool = False  # 1-B: opt-in auto stop from remaining budget
    preload_bars: int = 0
    spec_version: str = "TMF-V1"

    def validate(self):
        if self.multiplier <= 0 or self.tick_size <= 0:
            raise InputError("multiplier/tick_size must be positive")
        if self.slippage_points < 0 or self.entry_fee < 0 or self.exit_fee < 0 or self.entry_tax < 0 or self.exit_tax < 0:
            raise InputError("slippage/fees/taxes must be >= 0")
        if self.tax_rate < 0 or self.max_consecutive_losses < 0:
            raise InputError("tax_rate/max_consecutive_losses must be >= 0")
        if self.max_entries_per_day < 0 or self.max_daily_net_loss < 0 or self.preload_bars < 0:
            raise InputError("limits must be >= 0")
        return self

    def to_jsonable(self):
        return {k: str(v) if isinstance(v, Decimal) else v for k, v in asdict(self).items()}

def load_config(path: str | None) -> Config:
    if not path:
        return Config().validate()
    p = Path(path)
    if not p.exists():
        raise InputError(f"config not found: {path}")
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        raise InputError(f"invalid config: {e}")
    flat = {}
    for v in data.values():
        if isinstance(v, dict):
            flat.update(v)
    flat.update({k: v for k, v in data.items() if not isinstance(v, dict)})
    cfg = Config()
    for k, v in flat.items():
        if not hasattr(cfg, k):
            raise InputError(f"unknown config key: {k}")
        cur = getattr(cfg, k)
        try:
            if isinstance(cur, bool):
                if not isinstance(v, bool):
                    raise InputError(f"bad type for config {k}: {v!r}")
            elif isinstance(cur, Decimal):
                v = Decimal(str(v))
            elif isinstance(cur, int):
                v = int(v)
            elif isinstance(cur, str):
                v = str(v)
        except Exception:
            raise InputError(f"bad type for config {k}: {v!r}")
        setattr(cfg, k, v)
    return cfg.validate()
