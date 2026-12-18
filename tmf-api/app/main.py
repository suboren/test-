"""TMF API Phase 1: /health /dates /bars. Read-only; engine core untouched."""
import os, sqlite3, json
from pathlib import Path
from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware

DB_PATH = os.environ.get("TMF_DB_PATH", str(Path(__file__).parent.parent / "data.sqlite"))

def allowed_origins():
    origins = [o.strip() for o in os.environ.get(
        "ALLOWED_ORIGINS", "https://suboren.github.io").split(",") if o.strip()]
    if os.environ.get("ENV") == "dev":
        origins += ["http://localhost:5173", "http://127.0.0.1:5173"]
    return [o for o in origins if o != "*"]


def _seed():
    if os.path.exists(DB_PATH):
        return
    seed_path = Path(__file__).parent.parent / "seed.json"
    if not seed_path.exists():
        return
    data = json.loads(seed_path.read_text(encoding="utf-8"))
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE bars (contract text, interval text, session text, trade_date text, bar_end_utc text, open real, high real, low real, close real, volume integer, source text, source_hash text, PRIMARY KEY(contract, interval, bar_end_utc))")
    conn.execute("CREATE TABLE data_gaps (contract text, trade_date text, session text, expected_bar_end_utc text)")
    conn.executemany("INSERT OR IGNORE INTO bars VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(b["contract"],b["interval"],b["session"],b["trade_date"],b["bar_end_utc"],b["open"],b["high"],b["low"],b["close"],b["volume"],b["source"],b["source_hash"]) for b in data["bars"]])
    conn.executemany("INSERT INTO data_gaps VALUES (?,?,?,?)",
        [(g["contract"],g["trade_date"],g["session"],g["expected_bar_end_utc"]) for g in data["data_gaps"]])
    conn.commit(); conn.close()
_seed()

app = FastAPI(title="tmf-api")
app.add_middleware(CORSMiddleware, allow_origins=allowed_origins(),
                   allow_methods=["GET", "POST"], allow_credentials=False)

def db():
    conn = sqlite3.connect(DB_PATH); conn.row_factory = sqlite3.Row; return conn

@app.get("/health")
def health():
    try:
        n = db().execute("SELECT COUNT(*) FROM bars").fetchone()[0]
        return {"status": "ok", "bars": n}
    except Exception as e:
        return {"status": "degraded", "error": str(e)}

@app.get("/dates")
def dates(contract: str = Query(None), session: str = Query(None)):
    q = "SELECT DISTINCT contract, trade_date, session, COUNT(*) n FROM bars WHERE 1=1"
    args = []
    if contract: q += " AND contract=?"; args.append(contract)
    if session: q += " AND session=?"; args.append(session)
    q += " GROUP BY contract, trade_date, session ORDER BY trade_date, session"
    return [dict(r) for r in db().execute(q, args)]

@app.get("/bars")
def bars(contract: str, trade_date: str, session: str = "day"):
    rows = db().execute(
        "SELECT contract,interval,session,trade_date,bar_end_utc,open,high,low,close,volume,source "
        "FROM bars WHERE contract=? AND trade_date=? AND session=? ORDER BY bar_end_utc",
        (contract, trade_date, session))
    gaps = db().execute(
        "SELECT expected_bar_end_utc FROM data_gaps WHERE contract=? AND trade_date=? AND session=?",
        (contract, trade_date, session))
    return {"contract": contract, "trade_date": trade_date, "session": session,
            "bars": [dict(r) for r in rows],
            "data_gaps": [r[0] for r in gaps]}
