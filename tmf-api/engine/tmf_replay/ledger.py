from __future__ import annotations
import json, sqlite3
from pathlib import Path

class Ledger:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS events(event_id TEXT PRIMARY KEY, bar_end_utc TEXT,
          occurred_at_utc TEXT, trade_date TEXT, contract TEXT, event TEXT, reason TEXT, precision TEXT);
        CREATE TABLE IF NOT EXISTS trades(trade_id TEXT PRIMARY KEY, trade_date TEXT, contract TEXT,
          direction TEXT, qty INTEGER, entry_bar_end_utc TEXT, entry_base TEXT, entry_fill TEXT,
          exit_bar_end_utc TEXT, exit_base TEXT, exit_fill TEXT, slippage_points TEXT,
          entry_fee TEXT, exit_fee TEXT, entry_tax TEXT, exit_tax TEXT,
          gross_pnl TEXT, net_pnl TEXT, exit_reason TEXT);
        CREATE TABLE IF NOT EXISTS day_stats(trade_date TEXT, contract TEXT, entries INTEGER,
          closed INTEGER, gross TEXT, net TEXT, fees TEXT, taxes TEXT, risk_rejects INTEGER,
          data_gaps INTEGER, unresolved INTEGER, PRIMARY KEY(trade_date, contract));
        CREATE TABLE IF NOT EXISTS checkpoint(id INTEGER PRIMARY KEY CHECK(id=1),
          last_bar_key TEXT, state_json TEXT);
        CREATE TABLE IF NOT EXISTS preloaded(contract TEXT, interval TEXT, bar_end_utc TEXT,
          PRIMARY KEY(contract, interval, bar_end_utc));
        """)
        self.conn.commit()

    def get_meta(self, k):
        r = self.conn.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r["v"] if r else None

    def set_meta(self, k, v):
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, v))

    def checkpoint(self):
        r = self.conn.execute("SELECT * FROM checkpoint WHERE id=1").fetchone()
        if not r:
            return None, None
        return r["last_bar_key"], json.loads(r["state_json"])

    def commit_bar(self, events, trades, day_stats, last_bar_key, state):
        """One transaction per bar: events + trades + stats + checkpoint."""
        with self.conn:
            for e in events:
                self.conn.execute("INSERT OR IGNORE INTO events VALUES(?,?,?,?,?,?,?,?)", e)
            for t in trades:
                self.conn.execute("INSERT OR IGNORE INTO trades VALUES(%s)" % ",".join("?" * len(t)), t)
            for d in day_stats:
                self.conn.execute("INSERT OR REPLACE INTO day_stats VALUES(?,?,?,?,?,?,?,?,?,?,?)", d)
            self.conn.execute("INSERT OR REPLACE INTO checkpoint VALUES(1,?,?)",
                              (last_bar_key, json.dumps(state, sort_keys=True)))

    def rows(self, table, order):
        return [dict(r) for r in self.conn.execute(f"SELECT * FROM {table} ORDER BY {order}")]

    def close(self):
        self.conn.close()
