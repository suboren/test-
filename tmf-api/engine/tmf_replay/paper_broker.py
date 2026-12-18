from __future__ import annotations
from decimal import Decimal, ROUND_HALF_UP
from .config import Config

def fill_price(base: Decimal, side: str, cfg: Config) -> Decimal:
    """side BUY/SELL; slippage applied once."""
    return base + cfg.slippage_points if side == "BUY" else base - cfg.slippage_points

def side_tax(fill: Decimal, cfg: Config, qty: int = 1) -> Decimal:
    """期交稅 = 成交價 × 契約乘數 × 口數 × 稅率，四捨五入到元。"""
    return (fill * cfg.multiplier * qty * cfg.tax_rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)

def entry_tax(fill: Decimal, cfg: Config, qty: int = 1) -> Decimal:
    """實際進場稅額 = 費率制期交稅 + 設定檔額外固定加收（cfg.entry_tax，預設 0）。

    注意：cfg.entry_tax/cfg.exit_tax 本身不是稅額，只是加收項；
    交易明細的 entry_tax/exit_tax 欄位記錄的是本函式算出的實際稅額。
    """
    return side_tax(fill, cfg, qty) + cfg.entry_tax

def exit_tax(fill: Decimal, cfg: Config, qty: int = 1) -> Decimal:
    """實際出場稅額 = 費率制期交稅 + 設定檔額外固定加收（cfg.exit_tax，預設 0）。"""
    return side_tax(fill, cfg, qty) + cfg.exit_tax

def pnl_detail(direction: int, entry_fill: Decimal, exit_fill: Decimal, cfg: Config, qty: int = 1):
    gross = direction * (exit_fill - entry_fill) * cfg.multiplier * qty
    fees = cfg.entry_fee + cfg.exit_fee
    entry_tax_amt = entry_tax(entry_fill, cfg, qty)
    exit_tax_amt = exit_tax(exit_fill, cfg, qty)
    taxes = entry_tax_amt + exit_tax_amt
    return {"gross": gross, "fees": fees, "taxes": taxes, "entry_tax": entry_tax_amt,
            "exit_tax": exit_tax_amt, "net": gross - fees - taxes}

def pnl(direction: int, entry_fill: Decimal, exit_fill: Decimal, cfg: Config):
    d = pnl_detail(direction, entry_fill, exit_fill, cfg)
    return d["gross"], d["fees"], d["taxes"], d["net"]
