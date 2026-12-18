"""TMF API Phase 1: /health /dates /bars. Read-only; engine core untouched."""
import os, sqlite3, json, urllib.request, urllib.parse, time
from collections import Counter
from pathlib import Path
from fastapi import FastAPI, Query, Response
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

SUPABASE_URL=os.environ.get("SUPABASE_URL","").rstrip("/")
SUPABASE_KEY=os.environ.get("SUPABASE_SECRET_KEY","")
_cache={}
def _sb_headers(key):
    # New sb_publishable_/sb_secret_ keys are not JWTs: Supabase accepts them
    # only in the apikey header; sending one as Bearer returns 403.
    # Legacy service_role/anon JWTs (eyJ...) go in both headers.
    headers={"apikey":key,"Range":"0-9999","Prefer":"count=exact"}
    if key.startswith("eyJ"):
        headers["Authorization"]="Bearer "+key
    return headers
def _sb(path, params=None):
    if not SUPABASE_URL or not SUPABASE_KEY: raise RuntimeError("supabase not configured")
    key=(path,tuple(sorted((params or {}).items())))
    if key in _cache and time.time()-_cache[key][0]<60: return _cache[key][1]
    url=SUPABASE_URL+"/rest/v1/"+path
    if params: url+="?"+urllib.parse.urlencode(params)
    req=urllib.request.Request(url,headers=_sb_headers(SUPABASE_KEY))
    with urllib.request.urlopen(req,timeout=10) as r:
        data=json.loads(r.read()); cr=r.headers.get("Content-Range","")
    out=(data,cr); _cache[key]=(time.time(),out); return out
def _sb_count():
    data,cr=_sb("bars",{"select":"contract","limit":"1"})
    return int(cr.rsplit("/",1)[-1])

app = FastAPI(title="tmf-api")
app.add_middleware(CORSMiddleware, allow_origins=allowed_origins(),
                   allow_methods=["GET", "POST"], allow_credentials=False)

def db():
    conn = sqlite3.connect(DB_PATH); conn.row_factory = sqlite3.Row; return conn

@app.get("/health")
def health():
    try:
        return {"status": "ok", "bars": _sb_count(), "source": "supabase"}
    except Exception as e:
        try:
            n = db().execute("SELECT COUNT(*) FROM bars").fetchone()[0]
            return {"status": "ok", "bars": n, "source": "seed", "supabase_error": str(e)[:200]}
        except Exception as e2:
            return {"status": "degraded", "error": str(e2), "source": "none"}

@app.get("/dates")
def dates(response: Response, contract: str = Query(None), session: str = Query(None)):
    try:
        params={"select":"contract,trade_date,session","limit":"10000"}
        if contract: params["contract"]="eq."+contract
        if session: params["session"]="eq."+session
        rows,_=_sb("bars",params)
        if not rows: raise RuntimeError("supabase empty; seed fallback")
        c=Counter((r["contract"],r["trade_date"],r["session"]) for r in rows)
        response.headers["X-Data-Source"]="supabase"
        return [{"contract":k[0],"trade_date":k[1],"session":k[2],"n":v} for k,v in sorted(c.items(),key=lambda x:(x[0][1],x[0][2]))]
    except Exception:
        response.headers["X-Data-Source"]="seed"
        q = "SELECT DISTINCT contract, trade_date, session, COUNT(*) n FROM bars WHERE 1=1"
        args = []
        if contract: q += " AND contract=?"; args.append(contract)
        if session: q += " AND session=?"; args.append(session)
        q += " GROUP BY contract, trade_date, session ORDER BY trade_date, session"
        return [dict(r) for r in db().execute(q, args)]

@app.get("/bars")
def bars(contract: str, trade_date: str, session: str = "day"):
    try:
        rows,_=_sb("bars",{"select":"contract,interval,session,trade_date,bar_end_utc,open,high,low,close,volume,source","contract":"eq."+contract,"trade_date":"eq."+trade_date,"session":"eq."+session,"order":"bar_end_utc.asc","limit":"1000"})
        if not rows: raise RuntimeError("supabase empty; seed fallback")
        for r in rows:
            for f in ("open","high","low","close"): r[f]=float(r[f])
        try:
            gaps,_=_sb("data_gaps",{"select":"expected_bar_end_utc","contract":"eq."+contract,"trade_date":"eq."+trade_date,"session":"eq."+session})
            gap_list=[g["expected_bar_end_utc"] for g in gaps]
        except Exception: gap_list=[]
        return {"contract":contract,"trade_date":trade_date,"session":session,"bars":rows,"data_gaps":gap_list,"data_source":"supabase"}
    except Exception:
        rows = db().execute(
            "SELECT contract,interval,session,trade_date,bar_end_utc,open,high,low,close,volume,source "
            "FROM bars WHERE contract=? AND trade_date=? AND session=? ORDER BY bar_end_utc",
            (contract, trade_date, session))
        gaps = db().execute(
            "SELECT expected_bar_end_utc FROM data_gaps WHERE contract=? AND trade_date=? AND session=?",
            (contract, trade_date, session))
        return {"contract": contract, "trade_date": trade_date, "session": session,
                "bars": [dict(r) for r in rows],
                "data_gaps": [r[0] for r in gaps], "data_source": "seed"}
