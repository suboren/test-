"""TMF API: /health /dates /bars /latest /daily /replay /backtest /health/data-quality.

Read path paginates Supabase PostgREST (1000-row cap) and normalizes known
data bugs (15:00 night bar, weekend night trade_date) via jobs.repair_bars;
raw rows are kept for data-quality checks so unrepaired DB state stays visible.
All trading math runs in the vendored Python engine (engine/tmf_replay);
the frontend only renders. Replay/backtest ids are opaque state tokens
(recompute-from-cursor design), so refresh/device change needs no server state.
"""
import base64, json, os, sqlite3, sys, time, urllib.parse, urllib.request
from collections import Counter, defaultdict
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
from fastapi import Depends, FastAPI, HTTPException, Query, Response
from pydantic import BaseModel

from jobs.repair_bars import normalize_bars, normalize_gaps, is_settlement
from app.auth import auth_enabled, rate_limit, require_owner
from app.cors_errors import check_required_env, install_cors_and_errors
from engine.tmf_replay.config import Config
from engine.tmf_replay.ledger import Ledger
from engine.tmf_replay.market_data import Bar
from engine.tmf_replay.metrics import summarize, time_split
from engine.tmf_replay.paper_broker import entry_tax, exit_tax
from engine.tmf_replay.replay import Engine
from engine.tmf_replay.strategy import day_direction_signals
from engine.tmf_replay.trading_calendar import Session

TAIPEI = timezone(timedelta(hours=8))
DB_PATH = os.environ.get("TMF_DB_PATH", str(ROOT / "data.sqlite"))
SOURCE_LABEL = "期交所每筆成交切 5 分K · 免費 30 日資料"
PRESET_ID = "day_direction_v1"
PRESET_NAME = "日盤方向 v1（10:45 方向 / 13:00 出場）"

def allowed_origins():
    origins = [o.strip() for o in os.environ.get(
        "ALLOWED_ORIGINS", "https://suboren.github.io").split(",") if o.strip()]
    if os.environ.get("ENV") == "dev":
        origins += ["http://localhost:5173", "http://127.0.0.1:5173",
                    "http://localhost:8000", "http://127.0.0.1:8000"]
    return [o for o in origins if o != "*"]

def _seed():
    if os.path.exists(DB_PATH):
        return
    seed_path = ROOT / "seed.json"
    if not seed_path.exists():
        return
    data = json.loads(seed_path.read_text(encoding="utf-8"))
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE bars (contract text, interval text, session text, trade_date text, bar_end_utc text, open real, high real, low real, close real, volume integer, source text, source_hash text, PRIMARY KEY(contract, interval, bar_end_utc))")
    conn.execute("CREATE TABLE data_gaps (contract text, trade_date text, session text, expected_bar_end_utc text)")
    conn.executemany("INSERT OR IGNORE INTO bars VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(b["contract"], b["interval"], b["session"], b["trade_date"], b["bar_end_utc"], b["open"], b["high"], b["low"], b["close"], b["volume"], b["source"], b.get("source_hash", "")) for b in data["bars"]])
    conn.executemany("INSERT INTO data_gaps VALUES (?,?,?,?)",
        [(g["contract"], g["trade_date"], g["session"], g["expected_bar_end_utc"]) for g in data["data_gaps"]])
    conn.commit(); conn.close()
_seed()

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.environ.get("SUPABASE_SECRET_KEY", "")
_cache = {}

def _sb_headers(key):
    # New sb_publishable_/sb_secret_ keys are not JWTs: apikey header only.
    # Legacy JWTs (eyJ...) go in both headers.
    headers = {"apikey": key, "Prefer": "count=exact"}
    if key.startswith("eyJ"):
        headers["Authorization"] = "Bearer " + key
    return headers

def _sb_page(path, params, offset, limit=1000):
    q = dict(params); q["limit"] = str(limit); q["offset"] = str(offset)
    url = SUPABASE_URL + "/rest/v1/" + path + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers=_sb_headers(SUPABASE_KEY))
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())

def _sb_all(path, params=None):
    """Paginate past PostgREST's 1000-row cap (the old /dates truncation bug)."""
    if not SUPABASE_URL or not SUPABASE_KEY:
        raise RuntimeError("supabase not configured")
    rows, offset = [], 0
    while True:
        page = _sb_page(path, params or {}, offset)
        rows.extend(page)
        if len(page) < 1000:
            return rows
        offset += 1000

def _sb(path, params=None):
    """Back-compat single-page helper (tests monkeypatch this)."""
    rows = _sb_all(path, params)
    return rows, f"0-{max(len(rows)-1,0)}/{len(rows)}"

def _seed_rows():
    conn = sqlite3.connect(DB_PATH); conn.row_factory = sqlite3.Row
    bars = [dict(r) for r in conn.execute(
        "SELECT contract,interval,session,trade_date,bar_end_utc,open,high,low,close,volume,source FROM bars ORDER BY bar_end_utc")]
    gaps = [dict(r) for r in conn.execute(
        "SELECT contract,trade_date,session,expected_bar_end_utc FROM data_gaps")]
    conn.close()
    return bars, gaps

def load_data():
    """Return dict(raw_bars, bars[normalized], gaps[normalized], raw_gaps, source).
    Cached 60s. Falls back to seed when Supabase is empty/unreachable."""
    hit = _cache.get("data")
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    try:
        raw = _sb_all("bars", {"select": "contract,interval,session,trade_date,bar_end_utc,open,high,low,close,volume,source",
                               "order": "bar_end_utc.asc"})
        if not raw:
            raise RuntimeError("supabase empty; seed fallback")
        try:
            raw_gaps = _sb_all("data_gaps", {"select": "contract,trade_date,session,expected_bar_end_utc"})
        except Exception:
            raw_gaps = []
        source = "supabase"
    except Exception:
        raw, raw_gaps = _seed_rows()
        source = "seed"
    for r in raw:
        for f in ("open", "high", "low", "close"):
            r[f] = float(r[f])
        r["trade_date"] = str(r["trade_date"])[:10]
    out = {"raw_bars": raw, "bars": normalize_bars(raw),
           "raw_gaps": raw_gaps, "gaps": normalize_gaps(raw_gaps), "source": source}
    _cache["data"] = (time.time(), out)
    return out

app = FastAPI(title="tmf-api")
# CORS：明確允許 Authorization（登入後的 POST 預檢原本被擋，iPhone 顯示 Load failed），
# 並讓未處理的 500 也帶 CORS 標頭，瀏覽器才看得到錯誤訊息與 error_id。
install_cors_and_errors(app, origins=allowed_origins())
check_required_env()

def _tp(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TAIPEI)

def _as_of(bars):
    return _tp(bars[-1]["bar_end_utc"]).strftime("%Y-%m-%d %H:%M") if bars else None

def _meta(data, bars):
    return {"data_source": data["source"], "source_label": SOURCE_LABEL,
            "data_as_of": _as_of(bars)}

def _expected_n(trade_date, session, contract):
    if session == "night":
        return 168
    return 57 if is_settlement(trade_date, contract) else 60

def _session_bars(data, trade_date, session, contract=None):
    rows = [b for b in data["bars"] if b["trade_date"] == trade_date and b["session"] == session
            and (contract is None or b["contract"] == contract)]
    if contract is None and rows:
        # near month = contract with max volume in that session
        vol = Counter()
        for b in rows:
            vol[b["contract"]] += b.get("volume") or 0
        contract = vol.most_common(1)[0][0]
        rows = [b for b in rows if b["contract"] == contract]
    return contract, sorted(rows, key=lambda b: b["bar_end_utc"])

def _with_ma(bars):
    closes = [b["close"] for b in bars]
    out = []
    for i, b in enumerate(bars):
        r = dict(b)
        for p in (5, 10, 20):
            r[f"ma{p}"] = round(sum(closes[i-p+1:i+1]) / p, 2) if i >= p - 1 else None
        out.append(r)
    return out

@app.get("/health")
def health():
    try:
        data = load_data()
        return {"status": "ok", "bars": len(data["bars"]), "source": data["source"],
                "auth": "enabled" if auth_enabled() else "disabled"}
    except Exception as e:
        return {"status": "degraded", "error": str(e)[:200], "source": "none"}

@app.get("/dates")
def dates(response: Response, contract: str = Query(None), session: str = Query(None)):
    data = load_data()
    rows = [b for b in data["bars"]
            if (not contract or b["contract"] == contract)
            and (not session or b["session"] == session)]
    c = Counter((b["contract"], b["trade_date"], b["session"]) for b in rows)
    response.headers["X-Data-Source"] = data["source"]
    return [{"contract": k[0], "trade_date": k[1], "session": k[2], "n": v,
             "expected_n": _expected_n(k[1], k[2], k[0])}
            for k, v in sorted(c.items(), key=lambda x: (x[0][1], x[0][2], x[0][0]))]

@app.get("/bars")
def bars(contract: str, trade_date: str, session: str = "day"):
    data = load_data()
    _, rows = _session_bars(data, trade_date, session, contract)
    gaps = [g["expected_bar_end_utc"] for g in data["gaps"]
            if g["contract"] == contract and g["trade_date"] == trade_date and g["session"] == session]
    return {"contract": contract, "trade_date": trade_date, "session": session,
            "bars": _with_ma(rows), "data_gaps": gaps,
            "expected_n": _expected_n(trade_date, session, contract),
            **_meta(data, rows)}

def session_summary(rows, prev_close):
    o, c = rows[0]["open"], rows[-1]["close"]
    h = max(b["high"] for b in rows); l = min(b["low"] for b in rows)
    return {"open": o, "high": h, "low": l, "close": c,
            "volume": sum(b.get("volume") or 0 for b in rows),
            "prev_close": prev_close,
            "change": c - prev_close if prev_close else None,
            "change_pct": round((c - prev_close) / prev_close * 100, 2) if prev_close else None,
            "amplitude_pct": round((h - l) / prev_close * 100, 2) if prev_close else None,
            "n_bars": len(rows),
            "expected_bars": _expected_n(rows[0]["trade_date"], rows[0]["session"], rows[0]["contract"])}

@app.get("/latest")
def latest(session: str = "day"):
    if session not in ("day", "night"):
        raise HTTPException(422, "session must be day or night")
    data = load_data()
    dates_avail = sorted({b["trade_date"] for b in data["bars"] if b["session"] == session})
    if not dates_avail:
        raise HTTPException(404, "無資料")
    trade_date = dates_avail[-1]
    contract, rows = _session_bars(data, trade_date, session)
    prev_close = prev_contract = None
    if len(dates_avail) > 1:
        prev_contract, prev_rows = _session_bars(data, dates_avail[-2], session)
        prev_close = prev_rows[-1]["close"] if prev_rows else None
    gaps = [g["expected_bar_end_utc"] for g in data["gaps"]
            if g["contract"] == contract and g["trade_date"] == trade_date and g["session"] == session]
    return {"contract": contract, "trade_date": trade_date, "session": session,
            "summary": session_summary(rows, prev_close),
            "prev_contract": prev_contract,
            "rollover": bool(prev_contract and prev_contract != contract),
            "bars": _with_ma(rows), "data_gaps": gaps,
            "next_update_hint": "日盤收盤後約 17:30 / 夜盤收盤後上午匯入（排程未自動化時以資料截止時間為準）",
            **_meta(data, rows)}

@app.get("/daily")
def daily(days: int = 20):
    data = load_data()
    dates_avail = sorted({b["trade_date"] for b in data["bars"] if b["session"] == "day"})[-days:]
    out, prev_contract = [], None
    for td in dates_avail:
        contract, rows = _session_bars(data, td, "day")
        if not rows:
            continue
        out.append({"trade_date": td, "contract": contract,
                    "open": rows[0]["open"], "high": max(b["high"] for b in rows),
                    "low": min(b["low"] for b in rows), "close": rows[-1]["close"],
                    "volume": sum(b.get("volume") or 0 for b in rows),
                    "n_bars": len(rows),
                    "rollover_from": prev_contract if prev_contract and prev_contract != contract else None})
        prev_contract = contract
    return {"daily": out, **_meta(data, data["bars"])}

# ---------- engine bridge ----------
def _to_engine_bars(rows):
    return [Bar(b["contract"], "5m",
                datetime.fromisoformat(b["bar_end_utc"].replace("Z", "+00:00")).astimezone(timezone.utc),
                Decimal(str(int(b["open"]))), Decimal(str(int(b["high"]))),
                Decimal(str(int(b["low"]))), Decimal(str(int(b["close"]))),
                b.get("volume")) for b in rows]

def _day_calendar(trade_date, contract):
    d = date.fromisoformat(trade_date)
    return {(d, contract): Session(d, contract, dtime(8, 45), dtime(13, 45),
                                    dtime(13, 30), dtime(13, 40))}

def compute_replay(rows, cursor, controls, session, auto_stop=False):
    """Recompute from scratch with only the first `cursor` bars visible."""
    visible = rows[:cursor]
    base = {"cursor": cursor, "total_bars": len(rows), "bars": _with_ma(visible),
            "controls": controls}
    if session == "night":
        return {**base, "events": [], "trades": [], "position": None,
                "pending_entry": None, "realized_net": "0", "halted": False,
                "mode": "observe", "night_observe_only": True,
                "unrealized": None, "fees_taxes": None}
    cfg = Config(auto_stop_from_daily_loss=auto_stop)
    ebars = _to_engine_bars(visible)
    signals = day_direction_signals(ebars)
    ctrl = {}
    for c in controls:
        ctrl.setdefault(datetime.fromisoformat(c["at_bar_end_utc"].replace("Z", "+00:00"))
                        .astimezone(timezone.utc), []).append(c["action"])
    ledger = Ledger(":memory:")
    eng = Engine(cfg, ebars, signals, _day_calendar(rows[0]["trade_date"], rows[0]["contract"]),
                 ledger, controls=ctrl, start_stop_new=True)
    if ebars:
        eng.run(None)
    events = ledger.rows("events", "event_id")
    if cursor < len(rows):
        # Partial reveal: end-of-data UNRESOLVED_EXIT is an artifact of
        # truncating the input, not a real event at this cursor.
        events = [e for e in events if e["event"] != "UNRESOLVED_EXIT"]
    trades = ledger.rows("trades", "trade_id")
    unrealized = None
    if eng.position and visible:
        last_close = Decimal(str(visible[-1]["close"]))
        direction = eng.position["direction"]
        gross = direction * (last_close - Decimal(eng.position["entry_fill"])) * cfg.multiplier
        est_exit_cost = cfg.exit_fee + exit_tax(last_close, cfg)
        est_net = (gross - cfg.entry_fee - entry_tax(Decimal(eng.position["entry_fill"]), cfg)
                   - est_exit_cost)
        unrealized = {"gross_at_close": str(gross),
                      "est_net_at_close": str(est_net),
                      "note": "以最後一根收盤價估算（含進出場費用與期交稅估計），未出場"}
    fees_taxes = None
    if trades:
        t = trades[-1]
        fees_taxes = {"entry_fee": t["entry_fee"], "exit_fee": t["exit_fee"],
                      "entry_tax": t["entry_tax"], "exit_tax": t["exit_tax"]}
    ledger.close()
    return {**base, "events": events, "trades": trades,
            "position": eng.position, "pending_entry": eng.pending_entry,
            "realized_net": str(eng.realized_net_today), "halted": eng.halted,
            "mode": "observe" if eng.manual_stop_new else "paper",
            "night_observe_only": False, "unrealized": unrealized,
            "fees_taxes": fees_taxes}

def _token(state):
    return base64.urlsafe_b64encode(json.dumps(state, separators=(",", ":")).encode()).decode().rstrip("=")

def _untoken(tok):
    try:
        pad = "=" * (-len(tok) % 4)
        return json.loads(base64.urlsafe_b64decode(tok + pad))
    except Exception:
        raise HTTPException(404, "replay/backtest id 無效")

class ReplayCreate(BaseModel):
    contract: str
    trade_date: str
    session: str = "day"
    preset_id: str = PRESET_ID
    auto_stop: bool = False

class Advance(BaseModel):
    n: int = 1

class Control(BaseModel):
    action: str

def _replay_state(state):
    data = load_data()
    _, rows = _session_bars(data, state["trade_date"], state["session"], state["contract"])
    if not rows:
        raise HTTPException(404, "該日無資料，不補造")
    state = dict(state)
    state["cursor"] = max(0, min(state.get("cursor", 0), len(rows)))
    result = compute_replay(rows, state["cursor"], state.get("controls", []), state["session"],
                            auto_stop=state.get("auto_stop", False))
    return {"id": _token(state), "contract": state["contract"],
            "trade_date": state["trade_date"], "session": state["session"],
            "preset_id": PRESET_ID, "preset_name": PRESET_NAME,
            **result, **_meta(data, rows)}

@app.post("/replay")
def replay_create(body: ReplayCreate, user=Depends(require_owner)):
    rate_limit(f"replay:{user}", 120)
    if body.session not in ("day", "night"):
        raise HTTPException(422, "session must be day or night")
    if body.preset_id != PRESET_ID:
        raise HTTPException(422, f"unknown preset_id {body.preset_id}")
    return _replay_state({"contract": body.contract, "trade_date": body.trade_date,
                          "session": body.session, "cursor": 0, "controls": [],
                          "auto_stop": body.auto_stop, "owner": user})

def _check_owner(state, user):
    if auth_enabled() and state.get("owner") != user:
        raise HTTPException(404, "replay/backtest id 無效")

@app.get("/replay/{rid}")
def replay_get(rid: str, user=Depends(require_owner)):
    state = _untoken(rid); _check_owner(state, user)
    return _replay_state(state)

@app.post("/replay/{rid}/advance")
def replay_advance(rid: str, body: Advance, user=Depends(require_owner)):
    rate_limit(f"replay:{user}", 120)
    state = _untoken(rid); _check_owner(state, user)
    state["cursor"] = state.get("cursor", 0) + max(0, body.n)
    return _replay_state(state)

@app.post("/replay/{rid}/control")
def replay_control(rid: str, body: Control, user=Depends(require_owner)):
    rate_limit(f"replay:{user}", 120)
    if body.action not in ("STOP_NEW", "RESUME", "FLATTEN_HALT"):
        raise HTTPException(422, "action must be STOP_NEW, RESUME or FLATTEN_HALT")
    state = _untoken(rid); _check_owner(state, user)
    if state.get("cursor", 0) < 1:
        raise HTTPException(422, "尚未揭露任何 K 棒，控制按鈕停用")
    mode = "observe"
    for c in state.get("controls", []):
        mode = {"RESUME": "paper", "STOP_NEW": "observe",
                "FLATTEN_HALT": "halted"}[c["action"]]
    if mode == "halted":
        raise HTTPException(409, "已停機，不能再操作")
    if body.action == "RESUME" and mode == "paper":
        raise HTTPException(409, "已在紙上演練中")
    if body.action == "STOP_NEW" and mode == "observe":
        raise HTTPException(409, "已在觀察模式（停新倉）")
    data = load_data()
    _, rows = _session_bars(data, state["trade_date"], state["session"], state["contract"])
    at = rows[min(state["cursor"], len(rows)) - 1]["bar_end_utc"]
    state.setdefault("controls", []).append(
        {"seq": len(state["controls"]) + 1, "at_bar_end_utc": at, "action": body.action})
    return _replay_state(state)

# ---------- backtest ----------
_validate_views = Counter()

class BacktestCreate(BaseModel):
    date_from: str
    date_to: str
    preset_id: str = PRESET_ID
    split: str = "all"
    auto_stop: bool = False

def run_backtest(data, date_from, date_to, split, auto_stop=False):
    all_dates = sorted({b["trade_date"] for b in data["bars"] if b["session"] == "day"})
    tune, validate = time_split(all_dates)
    allowed = {"tune": set(tune), "validate": set(validate), "all": set(all_dates)}[split]
    dates_run = [d for d in all_dates if date_from <= d <= date_to and d in allowed]
    cfg = Config(auto_stop_from_daily_loss=auto_stop)
    trades, daily_rows = [], []
    for td in dates_run:
        contract, rows = _session_bars(data, td, "day")
        if not rows:
            continue
        ebars = _to_engine_bars(rows)
        ledger = Ledger(":memory:")
        eng = Engine(cfg, ebars, day_direction_signals(ebars),
                     _day_calendar(td, contract), ledger)
        eng.run(None)
        day_trades = ledger.rows("trades", "trade_id")
        ledger.close()
        for t in day_trades:
            t = dict(t); t["trade_date"] = td; t["contract"] = contract
            trades.append(t)
        daily_rows.append({"trade_date": td, "contract": contract,
                           "trades": len(day_trades),
                           "net": str(sum((Decimal(t["net_pnl"]) for t in day_trades), Decimal(0))),
                           "n_bars": len(rows),
                           "expected_n": _expected_n(td, "day", contract)})
    summary = summarize(trades, sample_days=len(dates_run))
    # drawdown duration in trading days: trades are <=1/day in this strategy,
    # but compute from trade dates spanned by the longest underwater stretch.
    nets = [Decimal(t["net_pnl"]) for t in trades]
    equity = peak = Decimal(0); peak_i = -1; cur_start = None; max_days = 0
    for i, n in enumerate(nets):
        equity += n
        if equity >= peak:
            if cur_start is not None:
                max_days = max(max_days, i - cur_start); cur_start = None
            peak, peak_i = equity, i
        elif cur_start is None:
            cur_start = peak_i
    if cur_start is not None and nets:
        max_days = max(max_days, len(nets) - 1 - cur_start)
    summary["max_drawdown_duration_days"] = max_days
    summary["trading_days_with_trades"] = len({t["trade_date"] for t in trades})
    return {"split": split, "date_from": date_from, "date_to": date_to,
            "dates_run": dates_run, "tune_range": [tune[0], tune[-1]] if tune else None,
            "validate_range": [validate[0], validate[-1]] if validate else None,
            "preset_id": PRESET_ID, "preset_name": PRESET_NAME,
            "summary": summary, "daily": daily_rows, "trades": trades,
            "sufficient_sample": summary["sufficient_sample"],
            "sample_warning": None if summary["sufficient_sample"] else
                f"樣本不足：{len(dates_run)} 個交易日 < 60，結果僅供功能驗證"}

@app.post("/backtest")
def backtest_create(body: BacktestCreate, user=Depends(require_owner)):
    rate_limit(f"backtest:{user}", 5)
    if body.split not in ("tune", "validate", "all"):
        raise HTTPException(422, "split must be tune, validate or all")
    if body.preset_id != PRESET_ID:
        raise HTTPException(422, f"unknown preset_id {body.preset_id}")
    data = load_data()
    result = run_backtest(data, body.date_from, body.date_to, body.split, body.auto_stop)
    if body.split == "validate":
        _validate_views[body.preset_id] += 1
    views = _validate_views[body.preset_id]
    state = {"date_from": body.date_from, "date_to": body.date_to, "split": body.split,
             "auto_stop": body.auto_stop, "owner": user}
    return {"id": _token(state), "status": "done",
            "validate_views": views,
            "validate_warning": "已查看驗證結果多次，結果可信度下降" if views > 1 else None,
            **result, **_meta(data, data["bars"])}

@app.get("/backtest/{bid}")
def backtest_get(bid: str, user=Depends(require_owner)):
    state = _untoken(bid); _check_owner(state, user)
    data = load_data()
    result = run_backtest(data, state["date_from"], state["date_to"], state["split"],
                          state.get("auto_stop", False))
    views = _validate_views[PRESET_ID]
    return {"id": bid, "status": "done", "validate_views": views,
            "validate_warning": "已查看驗證結果多次，結果可信度下降" if views > 1 else None,
            **result, **_meta(data, data["bars"])}

# ---------- data quality ----------
@app.get("/health/data-quality")
def data_quality():
    data = load_data()
    raw = data["raw_bars"]
    c = Counter((b["contract"], b["trade_date"], b["session"]) for b in raw)
    bad_count, weekend_night, has_1500 = [], [], []
    for (contract, td, session), n in sorted(c.items()):
        exp = _expected_n(td, session, contract)
        if n != exp:
            bad_count.append({"contract": contract, "trade_date": td,
                              "session": session, "n": n, "expected_n": exp})
        if session == "night" and date.fromisoformat(td).weekday() >= 5:
            weekend_night.append({"contract": contract, "trade_date": td})
    for b in raw:
        if b["session"] == "night" and _tp(b["bar_end_utc"]).strftime("%H:%M") == "15:00":
            has_1500.append({"contract": b["contract"], "trade_date": b["trade_date"]})
    # engine self-check on 2026-12-15 known answer
    _, rows = _session_bars(data, "2026-12-15", "day", "TMF202612")
    selfcheck = {"ok": None, "expected_net": "1631", "got": None,
                 "note": "2026-12-15 資料不在目前資料集，未檢查" if not rows else ""}
    if rows:
        r = compute_replay(rows, len(rows),
                           [{"at_bar_end_utc": rows[0]["bar_end_utc"], "action": "RESUME"}], "day")
        got = r["trades"][0]["net_pnl"] if r["trades"] else None
        selfcheck = {"ok": got == "1631", "expected_net": "1631", "got": got, "note": ""}
    tests = {"passed": None, "total": None, "run_at": None, "commit_sha": None,
             "note": "尚無 CI 紀錄（ci_runs 空或未建表）"}
    try:
        ci = _sb_all("ci_runs", {"select": "run_at,commit_sha,passed,failed,total",
                                 "order": "run_at.desc", "limit": "1"})
        if ci:
            tests = {"passed": ci[0]["passed"], "failed": ci[0]["failed"],
                     "total": ci[0]["total"], "run_at": ci[0]["run_at"],
                     "commit_sha": (ci[0]["commit_sha"] or "")[:7], "note": ""}
    except Exception:
        test_report = ROOT / "test-report.json"
        if test_report.exists():
            try:
                tests = json.loads(test_report.read_text())
            except Exception:
                pass
    ingest = {}
    for sess in ("day", "night"):
        ingest[sess] = {"last_run": None, "bars": None, "ok": None, "status": None,
                        "trade_date": None, "stale": None,
                        "note": "尚無 ingest_runs 紀錄（排程未部署或未跑）"}
    try:
        runs = _sb_all("ingest_runs",
                       {"select": "run_at,session,trade_date,status,bars_written,gaps,ok",
                        "order": "run_at.desc", "limit": "50"})
        today = datetime.now(TAIPEI).date()
        for sess in ("day", "night"):
            mine = [r for r in runs if r["session"] == sess]
            if not mine:
                continue
            last = mine[0]
            last_ok = next((r for r in mine if r["status"] in ("ok", "holiday")
                            or r.get("ok")), None)
            stale = None
            if last_ok:
                d0 = date.fromisoformat(str(last_ok["trade_date"])[:10])
                biz, d = 0, d0
                while d < today:
                    d += timedelta(days=1)
                    if d.weekday() < 5:
                        biz += 1
                stale = biz > 2
            ingest[sess] = {"last_run": last["run_at"], "bars": last["bars_written"],
                            "ok": last.get("ok"), "status": last.get("status"),
                            "trade_date": str(last["trade_date"])[:10],
                            "stale": stale, "note": ""}
    except Exception:
        pass
    red = bool(bad_count or weekend_night or has_1500 or selfcheck["ok"] is False
               or (tests.get("failed") or 0) > 0
               or any(v["stale"] for v in ingest.values()))
    yellow = bool(data["gaps"] or tests["passed"] is None or selfcheck["ok"] is None
                  or any(v["last_run"] is None for v in ingest.values()))
    return {"status": "red" if red else ("yellow" if yellow else "green"),
            "data_source": data["source"], "source_label": SOURCE_LABEL,
            "data_as_of": _as_of(data["bars"]),
            "raw_bars": len(raw), "normalized_bars": len(data["bars"]),
            "tests": tests,
            "sessions": {"checked": len(c), "bad_count": bad_count,
                         "weekend_night": weekend_night, "has_1500_bar": has_1500},
            "gaps": data["gaps"],
            "ingest": ingest,
            "engine_selfcheck": selfcheck}
