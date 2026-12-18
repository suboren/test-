from __future__ import annotations
import hashlib, json
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path
from .config import Config, InputError
from .ledger import Ledger
from .market_data import Bar, Signal, TAIPEI, load_bars, load_signals
from .paper_broker import entry_tax, exit_tax, fill_price, pnl, pnl_detail
from .risk_guard import entry_block_reason
from .trading_calendar import Session, load_calendar

def _iso(dt): return dt.astimezone(timezone.utc).isoformat()
def _d(v): return None if v is None else str(v)
def _dec(v): return None if v is None else Decimal(v)

class CrashSimulated(Exception):
    pass

class Engine:
    def __init__(self, cfg: Config, bars, signals, calendar, ledger: Ledger,
                 crash_after_commits: int | None = None, crash_before_commit_at: int | None = None,
                 controls: dict | None = None, start_stop_new: bool = False):
        self.cfg, self.bars, self.signals, self.calendar, self.ledger = cfg, bars, signals, calendar, ledger
        self.controls = controls or {}  # {bar_end_utc: [STOP_NEW|RESUME|FLATTEN_HALT]}
        self.crash_after, self.crash_before = crash_after_commits, crash_before_commit_at
        self.commits = 0
        # state (serialized in checkpoint)
        self.seq = 0
        self.position = None      # dict
        self.pending_entry = None # dict
        self.pending_exit = False
        self.day = None           # current trade_date iso
        self.entries_today = 0
        self.realized_net_today = Decimal("0")
        self.data_anomaly_today = False
        self.unresolved = False
        self.halted = False
        self.prev_expected_end = None  # iso taipei
        self.stats = {}  # (date,contract) -> dict of str/int
        self.manual_stop_new = start_stop_new
        self.manual_flatten = False
        self.consecutive_losses = 0
        self.daily_loss_flatten = False  # MTM guard tripped; flatten next open
        self.daily_loss_lock = False     # no re-entry for the rest of the day
        self._ev, self._tr = [], []

    # ---- state io ----
    def state(self):
        return {"seq": self.seq, "position": self.position, "pending_entry": self.pending_entry,
                "pending_exit": self.pending_exit, "day": self.day,
                "entries_today": self.entries_today, "realized_net_today": str(self.realized_net_today),
                "data_anomaly_today": self.data_anomaly_today, "unresolved": self.unresolved,
                "halted": self.halted, "prev_expected_end": self.prev_expected_end,
                "stats": {f"{k[0]}|{k[1]}": v for k, v in self.stats.items()},
                "manual_stop_new": self.manual_stop_new, "manual_flatten": self.manual_flatten,
                "consecutive_losses": self.consecutive_losses,
                "daily_loss_flatten": self.daily_loss_flatten,
                "daily_loss_lock": self.daily_loss_lock}

    def restore(self, s):
        self.seq = s["seq"]; self.position = s["position"]; self.pending_entry = s["pending_entry"]
        self.pending_exit = s["pending_exit"]; self.day = s["day"]
        self.entries_today = s["entries_today"]; self.realized_net_today = Decimal(s["realized_net_today"])
        self.data_anomaly_today = s["data_anomaly_today"]; self.unresolved = s["unresolved"]
        self.halted = s["halted"]; self.prev_expected_end = s["prev_expected_end"]
        self.stats = {tuple(k.split("|")): v for k, v in s["stats"].items()}
        self.manual_stop_new = s.get("manual_stop_new", False)
        self.manual_flatten = s.get("manual_flatten", False)
        self.consecutive_losses = s.get("consecutive_losses", 0)
        self.daily_loss_flatten = s.get("daily_loss_flatten", False)
        self.daily_loss_lock = s.get("daily_loss_lock", False)

    def stat(self, date_iso, contract):
        return self.stats.setdefault((date_iso, contract),
            {"entries": 0, "closed": 0, "gross": "0", "net": "0", "fees": "0", "taxes": "0",
             "risk_rejects": 0, "data_gaps": 0, "unresolved": 0})

    def event(self, bar, occurred, event, reason="", precision="BAR"):
        self.seq += 1
        self._ev.append((f"E{self.seq:06d}", _iso(bar.bar_end_utc), _iso(occurred),
                         bar.bar_end_taipei.date().isoformat(), bar.contract, event, reason, precision))

    # ---- fills ----
    def close_position(self, bar, base: Decimal, reason: str, precision: str, occurred):
        pos = self.position
        direction = pos["direction"]
        side = "SELL" if direction == 1 else "BUY"
        fill = fill_price(base, side, self.cfg)
        d = pnl_detail(direction, Decimal(pos["entry_fill"]), fill, self.cfg)
        gross, fees, taxes, net = d["gross"], d["fees"], d["taxes"], d["net"]
        self.consecutive_losses = self.consecutive_losses + 1 if net < 0 else 0
        date_iso = bar.bar_end_taipei.date().isoformat()
        self._tr.append((pos["trade_id"], pos["trade_date"], bar.contract,
                         "LONG" if direction == 1 else "SHORT", 1,
                         pos["entry_bar_end_utc"], pos["entry_base"], pos["entry_fill"],
                         _iso(bar.bar_end_utc), str(base), str(fill), str(self.cfg.slippage_points),
                         str(self.cfg.entry_fee), str(self.cfg.exit_fee),
                         str(d["entry_tax"]), str(d["exit_tax"]),
                         str(gross), str(net), reason))
        st = self.stat(pos["trade_date"], bar.contract)
        st["closed"] += 1
        st["gross"] = str(Decimal(st["gross"]) + gross); st["net"] = str(Decimal(st["net"]) + net)
        st["fees"] = str(Decimal(st["fees"]) + fees); st["taxes"] = str(Decimal(st["taxes"]) + taxes)
        if pos["trade_date"] == date_iso:
            self.realized_net_today += net
        self.event(bar, occurred, "EXIT_FILL", reason, precision)
        self.position = None
        self.pending_exit = False

    def try_entry(self, bar, session: Session, open_dt):
        p = self.pending_entry
        self.pending_entry = None
        date_iso = bar.bar_end_taipei.date().isoformat()
        def reject(reason):
            self.event(bar, open_dt, "ENTRY_REJECTED", reason, "OPEN")
            if reason in ("MAX_ENTRIES_PER_DAY", "MAX_DAILY_NET_LOSS", "DATA_ANOMALY_LOCK", "MAX_CONSECUTIVE_LOSSES"):
                self.stat(date_iso, bar.contract)["risk_rejects"] += 1
        if p["trade_date"] != date_iso:
            return reject("SIGNAL_EXPIRED_OTHER_DAY")
        if open_dt >= session.dt(session.allow_entry_until):
            return reject("ENTRY_CUTOFF")
        if self.manual_stop_new:
            return reject("MANUAL_STOP_NEW")
        if self.daily_loss_lock:
            return reject("MAX_DAILY_NET_LOSS")
        block = entry_block_reason(self.cfg, self.entries_today, self.realized_net_today,
                                   self.data_anomaly_today, self.consecutive_losses)
        if block:
            return reject(block)
        direction = p["direction"]; base = bar.open
        stop, target = _dec(p["stop"]), _dec(p["target"])
        if direction == 1:
            if stop is not None and not stop < base: return reject("STOP_NOT_BELOW_ENTRY")
            if target is not None and not target > base: return reject("TARGET_NOT_ABOVE_ENTRY")
        else:
            if stop is not None and not stop > base: return reject("STOP_NOT_ABOVE_ENTRY")
            if target is not None and not target < base: return reject("TARGET_NOT_BELOW_ENTRY")
        fill = fill_price(base, "BUY" if direction == 1 else "SELL", self.cfg)
        if stop is None and self.cfg.auto_stop_from_daily_loss:
            stop = self.auto_stop_price(direction, fill)
            if stop is None:
                return reject("MAX_DAILY_NET_LOSS")
        self.seq += 1
        self.position = {"trade_id": f"T{self.seq:06d}", "direction": direction,
                         "trade_date": date_iso, "entry_bar_end_utc": _iso(bar.bar_end_utc),
                         "entry_base": str(base), "entry_fill": str(fill),
                         "stop": _d(stop), "target": _d(target)}
        self.entries_today += 1
        self.stat(date_iso, bar.contract)["entries"] += 1
        # ENTRY_FILL uses its own event id (seq already consumed for trade id stability)
        self._ev.append((f"E{self.seq:06d}", _iso(bar.bar_end_utc), _iso(open_dt),
                         date_iso, bar.contract, "ENTRY_FILL",
                         "LONG" if direction == 1 else "SHORT", "OPEN"))

    def unrealized_net_at(self, close: Decimal) -> Decimal:
        """Net if exited at `close` (exit slippage/fees/taxes included)."""
        pos = self.position
        side = "SELL" if pos["direction"] == 1 else "BUY"
        fill = fill_price(close, side, self.cfg)
        return pnl_detail(pos["direction"], Decimal(pos["entry_fill"]), fill, self.cfg)["net"]

    def check_daily_loss_mtm(self, bar):
        """1-A: at bar close, realized+unrealized <= -limit -> flatten next
        open and lock entries for the day. Uses only close-known prices."""
        if (not self.position or self.daily_loss_flatten
                or not self.cfg.daily_loss_mtm_guard
                or self.cfg.max_daily_net_loss <= 0):
            return
        mtm = self.realized_net_today + self.unrealized_net_at(bar.close)
        if mtm <= -self.cfg.max_daily_net_loss:
            self.daily_loss_flatten = True
            self.daily_loss_lock = True
            if self.pending_entry:
                self.pending_entry = None
            self.event(bar, bar.bar_end_utc, "RISK_FLATTEN_SCHEDULED",
                       f"DAILY_LOSS_MTM {mtm}", "BAR")

    def auto_stop_price(self, direction, entry_fill):
        """1-B: stop from remaining daily-loss budget; None if budget cannot
        cover round-trip costs (entry then rejected, never unprotected)."""
        if self.cfg.max_daily_net_loss <= 0:
            return None
        budget = self.cfg.max_daily_net_loss + self.realized_net_today
        costs = (self.cfg.entry_fee + self.cfg.exit_fee
                 + entry_tax(entry_fill, self.cfg) + exit_tax(entry_fill, self.cfg)
                 + self.cfg.slippage_points * self.cfg.multiplier)
        pts = ((budget - costs) / self.cfg.multiplier / self.cfg.tick_size).to_integral_value(
            rounding=ROUND_FLOOR) * self.cfg.tick_size
        if pts < self.cfg.tick_size:
            return None
        return entry_fill - pts if direction == 1 else entry_fill + pts

    def apply_controls(self, bar):
        for action in self.controls.get(bar.bar_end_utc, []):
            if action == "STOP_NEW":
                self.manual_stop_new = True
                self.event(bar, bar.bar_end_utc, "CONTROL", "STOP_NEW", "BAR")
                if self.pending_entry:
                    self.pending_entry = None
                    self.event(bar, bar.bar_end_utc, "ENTRY_CANCELLED", "MANUAL_STOP_NEW", "BAR")
            elif action == "RESUME":
                self.manual_stop_new = False
                self.event(bar, bar.bar_end_utc, "CONTROL", "RESUME", "BAR")
            elif action == "FLATTEN_HALT":
                self.manual_flatten = True
                self.event(bar, bar.bar_end_utc, "CONTROL", "FLATTEN_HALT", "BAR")
                if self.pending_entry:
                    self.pending_entry = None
                    self.event(bar, bar.bar_end_utc, "ENTRY_CANCELLED", "MANUAL_FLATTEN_HALT", "BAR")
                if not self.position:
                    self.halted = True
            else:
                raise InputError(f"unknown control action {action!r}")

    def check_stop_target(self, bar, open_dt):
        pos = self.position
        if not pos:
            return
        stop, target = _dec(pos["stop"]), _dec(pos["target"])
        if stop is None and target is None:
            return
        d = pos["direction"]
        # gap at open
        if stop is not None and ((d == 1 and bar.open <= stop) or (d == -1 and bar.open >= stop)):
            return self.close_position(bar, bar.open, "STOP_LOSS_GAP", "OPEN", open_dt)
        if target is not None and ((d == 1 and bar.open >= target) or (d == -1 and bar.open <= target)):
            return self.close_position(bar, target, "TAKE_PROFIT_GAP", "OPEN", open_dt)
        hit_stop = stop is not None and bar.low <= stop <= bar.high
        hit_target = target is not None and bar.low <= target <= bar.high
        if hit_stop and hit_target:
            self.event(bar, bar.bar_end_utc, "AMBIGUOUS_BOTH_HIT", "STOP_FIRST", "BAR")
            return self.close_position(bar, stop, "STOP_LOSS", "BAR", bar.bar_end_utc)
        if hit_stop:
            return self.close_position(bar, stop, "STOP_LOSS", "BAR", bar.bar_end_utc)
        if hit_target:
            return self.close_position(bar, target, "TAKE_PROFIT", "BAR", bar.bar_end_utc)

    # ---- main ----
    def run(self, resume_from_key: str | None):
        contracts = {b.contract for b in self.bars}
        if len(contracts) > 1:
            raise InputError(f"V1 single contract only, got {sorted(contracts)}")
        skipping = resume_from_key is not None
        processed = 0
        for bar in self.bars:
            key = f"{bar.contract}|{bar.interval}|{_iso(bar.bar_end_utc)}"
            if skipping:
                if key == resume_from_key:
                    skipping = False
                continue
            if self.halted:
                break
            self._ev, self._tr = [], []
            self.process_bar(bar)
            processed += 1
            if self.crash_before is not None and processed == self.crash_before:
                raise CrashSimulated(f"simulated crash before commit {processed}")
            day_rows = [(d, c, s["entries"], s["closed"], s["gross"], s["net"], s["fees"],
                         s["taxes"], s["risk_rejects"], s["data_gaps"], s["unresolved"])
                        for (d, c), s in sorted(self.stats.items())]
            self.ledger.commit_bar(self._ev, self._tr, day_rows, key, self.state())
            self.commits += 1
            if self.crash_after is not None and self.commits == self.crash_after:
                raise CrashSimulated(f"simulated crash after commit {self.commits}")
        # end-of-data: unresolved position / pending
        self._ev, self._tr = [], []
        if self.position and not self.unresolved:
            last = self.bars[-1] if self.bars else None
            if last:
                self.unresolved = True
                st = self.stat(self.position["trade_date"], last.contract)
                st["unresolved"] = 1
                self.event(last, last.bar_end_utc, "UNRESOLVED_EXIT", "NO_TAIL_BAR", "BAR")
                day_rows = [(d, c, s["entries"], s["closed"], s["gross"], s["net"], s["fees"],
                             s["taxes"], s["risk_rejects"], s["data_gaps"], s["unresolved"])
                            for (d, c), s in sorted(self.stats.items())]
                key = f"{last.contract}|{last.interval}|{_iso(last.bar_end_utc)}"
                self.ledger.commit_bar(self._ev, self._tr, day_rows, key, self.state())
        return processed

    def process_bar(self, bar: Bar):
        taipei_end = bar.bar_end_taipei
        date_iso = taipei_end.date().isoformat()
        session = self.calendar.get((taipei_end.date(), bar.contract))
        open_dt = taipei_end - timedelta(minutes=5)
        if session is None:
            self.event(bar, bar.bar_end_utc, "NO_CALENDAR", "HOLIDAY_OR_MISSING", "BAR")
            if self.pending_entry:
                self.pending_entry = None
                self.event(bar, bar.bar_end_utc, "ENTRY_CANCELLED", "NO_CALENDAR", "BAR")
            return
        # new trade day
        if self.day != date_iso:
            if self.position and self.day is not None:
                # prior day unresolved: stop, do not clear
                self.unresolved = True; self.halted = True
                st = self.stat(self.position["trade_date"], bar.contract); st["unresolved"] = 1
                self.event(bar, bar.bar_end_utc, "UNRESOLVED_EXIT", "PRIOR_DAY_UNRESOLVED", "BAR")
                return
            self.day = date_iso
            self.entries_today = 0
            self.realized_net_today = Decimal("0")
            self.data_anomaly_today = False
            self.daily_loss_flatten = False
            self.daily_loss_lock = False
            self.prev_expected_end = None
            if self.pending_entry:
                self.pending_entry = None
                self.event(bar, open_dt, "ENTRY_CANCELLED", "SIGNAL_EXPIRED_OTHER_DAY", "OPEN")
            self.pending_exit = False
        # gap detection within session
        expected = session.expected_bar_ends()
        if taipei_end not in expected:
            self.event(bar, bar.bar_end_utc, "BAR_OUTSIDE_SESSION", "", "BAR")
            return
        idx = expected.index(taipei_end)
        prev_end = (datetime.fromisoformat(self.prev_expected_end)
                    if self.prev_expected_end else None)
        gap = False
        if prev_end is None and idx > 0:
            gap = True
        elif prev_end is not None and taipei_end - prev_end > timedelta(minutes=5):
            gap = True
        if gap:
            self.data_anomaly_today = True
            self.stat(date_iso, bar.contract)["data_gaps"] += 1
            self.event(bar, open_dt, "DATA_GAP", "MISSING_BARS", "BAR")
            if self.pending_entry:
                self.pending_entry = None
                self.event(bar, open_dt, "ENTRY_CANCELLED", "DATA_GAP", "OPEN")
        self.prev_expected_end = taipei_end.isoformat()
        # 1) open: exits first
        exited_at_open = False
        if self.position and self.manual_flatten:
            self.close_position(bar, bar.open, "MANUAL_FLATTEN_HALT", "OPEN", open_dt)
            exited_at_open = True
            self.halted = True
        elif self.position and self.daily_loss_flatten:
            self.close_position(bar, bar.open, "DAILY_LOSS_LIMIT", "OPEN", open_dt)
            self.daily_loss_flatten = False
            exited_at_open = True
        elif self.position and open_dt >= session.dt(session.liquidation_at):
            reason = "FORCED_LIQUIDATION" + ("_DELAYED_BY_GAP" if gap else "")
            self.close_position(bar, bar.open, reason, "OPEN", open_dt)
            exited_at_open = True
        elif self.position and self.pending_exit:
            self.close_position(bar, bar.open, "SIGNAL_EXIT", "OPEN", open_dt)
            exited_at_open = True
        # 2) open: pending entry (not if exited this open)
        if self.pending_entry and not self.position:
            if exited_at_open:
                self.pending_entry = None
                self.event(bar, open_dt, "ENTRY_CANCELLED", "EXITED_SAME_OPEN", "OPEN")
            else:
                self.try_entry(bar, session, open_dt)
        elif self.pending_entry and self.position:
            self.pending_entry = None
            self.event(bar, open_dt, "ENTRY_IGNORED", "ALREADY_IN_POSITION", "OPEN")
        # 3) intrabar stop/target
        self.check_stop_target(bar, open_dt)
        # 3b) MTM daily-loss guard at close (next-open flatten)
        self.check_daily_loss_mtm(bar)
        # 4) close: read signal
        sig = self.signals.get((bar.contract, bar.bar_end_utc))
        if sig and sig.action != "HOLD":
            if sig.action in ("ENTER_LONG", "ENTER_SHORT"):
                if self.manual_stop_new:
                    self.event(bar, bar.bar_end_utc, "SIGNAL_IGNORED", "MANUAL_STOP_NEW", "BAR")
                elif self.position:
                    self.event(bar, bar.bar_end_utc, "SIGNAL_IGNORED", "ALREADY_IN_POSITION", "BAR")
                elif self.pending_entry:
                    self.event(bar, bar.bar_end_utc, "SIGNAL_IGNORED", "ENTRY_ALREADY_PENDING", "BAR")
                else:
                    self.pending_entry = {"direction": 1 if sig.action == "ENTER_LONG" else -1,
                                          "trade_date": date_iso,
                                          "stop": _d(sig.stop_price), "target": _d(sig.target_price)}
                    self.event(bar, bar.bar_end_utc, "SIGNAL_ACCEPTED", sig.action, "BAR")
            elif sig.action == "EXIT":
                if self.position:
                    self.pending_exit = True
                    self.event(bar, bar.bar_end_utc, "SIGNAL_ACCEPTED", "EXIT", "BAR")
                else:
                    self.event(bar, bar.bar_end_utc, "SIGNAL_IGNORED", "FLAT", "BAR")
        self.apply_controls(bar)

def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest() if path else None

