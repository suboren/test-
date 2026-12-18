"""Owner-only auth for write/compute endpoints (round-3 item 2).

Read endpoints stay public. POST /replay*, /backtest require a Supabase
Auth access token belonging to an allowlisted owner user id, plus a
per-user rate limit. Enforcement turns on when AUTH_REQUIRED=1 or
OWNER_USER_IDS is set; until the owner account is configured the API
keeps working but /health reports auth="disabled" so the gap is visible
(never silently pretend it is protected).

Token verification delegates to Supabase Auth (GET /auth/v1/user) using
the service key from the environment (Secret Manager in production);
no key value ever appears in code, frontend, or repo.
"""
import json, os, time, urllib.request
from collections import defaultdict, deque
from fastapi import Header, HTTPException, Request

def _owners():
    return {x.strip() for x in os.environ.get("OWNER_USER_IDS", "").split(",") if x.strip()}

def auth_enabled():
    return os.environ.get("AUTH_REQUIRED") == "1" or bool(_owners())

def verify_token(token):
    """Return Supabase user dict or raise HTTPException(401)."""
    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_SECRET_KEY", "")
    if not url or not key:
        raise HTTPException(503, "登入驗證未設定（SUPABASE_URL/金鑰缺失）")
    headers = {"apikey": key, "Authorization": "Bearer " + token}
    req = urllib.request.Request(url + "/auth/v1/user", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except Exception:
        raise HTTPException(401, "登入已失效，請重新登入")

def require_owner(request: Request, authorization: str = Header(default="")):
    """FastAPI dependency. Returns owner user id (or 'anonymous' when
    enforcement is not yet configured, for rate-limit keying)."""
    if not auth_enabled():
        return "anonymous:" + (request.client.host if request.client else "?")
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "請先登入")
    user = verify_token(authorization[7:])
    uid = user.get("id")
    if uid not in _owners():
        raise HTTPException(403, "沒有權限")
    return uid

_hits = defaultdict(deque)

def rate_limit(key: str, limit: int, per_sec: int = 60):
    q, now = _hits[key], time.time()
    while q and now - q[0] > per_sec:
        q.popleft()
    if len(q) >= limit:
        raise HTTPException(429, "操作太頻繁，請稍後再試")
    q.append(now)
