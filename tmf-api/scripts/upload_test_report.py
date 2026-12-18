#!/usr/bin/env python3
"""Upload pytest-json-report summary to Supabase ci_runs (round-3 item 4).
Usage: SUPABASE_URL=... SUPABASE_SERVICE_KEY=... \
  python scripts/upload_test_report.py test-report.json <commit_sha>
Service key comes from GitHub Actions secrets only; never commit a value.
New sb_ keys go in apikey header only (not Bearer)."""
import json, os, sys, urllib.request

def main():
    r = json.load(open(sys.argv[1]))["summary"]
    row = {"commit_sha": sys.argv[2], "passed": r.get("passed", 0),
           "failed": r.get("failed", 0), "total": r.get("total", 0)}
    key = os.environ["SUPABASE_SERVICE_KEY"]
    headers = {"apikey": key, "Content-Type": "application/json"}
    if key.startswith("eyJ"):
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(
        os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1/ci_runs",
        data=json.dumps(row).encode(), method="POST", headers=headers)
    urllib.request.urlopen(req, timeout=15)
    print("ci_runs row:", row)

if __name__ == "__main__":
    main()
