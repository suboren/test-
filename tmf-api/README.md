# tmf-api Phase 1

FastAPI /health /dates /bars（唯讀），引擎核心（tmf-v1）未修改。

## 本機
```bash
python3 -m venv .venv && .venv/bin/pip install fastapi uvicorn httpx pytest
.venv/bin/python jobs/import_bars.py --raw-dir raw   # 或 --download 抓期交所前30交易日
ENV=dev .venv/bin/uvicorn app.main:app --port 8000
.venv/bin/python -m pytest tests -q
```
環境變數：`ALLOWED_ORIGINS`（逗號分隔，正式 `https://suboren.github.io`，不用 `*`）、
`ENV=dev` 才加 localhost:5173、`TMF_DB_PATH`、`DATABASE_URL`（Supabase，部署時走 Secret Manager，不寫死）。

## Supabase
SQL editor 執行 `sql/schema.sql`（bars/data_gaps/presets/replay_sessions/replay_events/backtest_runs + RLS）。

## Cloud Run 部署（等 Lin 核准預算警示後才實際部署）
```bash
gcloud run deploy tmf-api --source . --region asia-east1 --allow-unauthenticated \
  --set-env-vars ALLOWED_ORIGINS=https://suboren.github.io \
  --set-secrets DATABASE_URL=tmf-database-url:latest
# 排程（Phase 3）：Cloud Scheduler 17:30 日盤 / 06:00 夜盤 -> Cloud Run Job jobs/import_bars.py --download
```
部署前：GCP 預算警示、Supabase 免費方案、Secret Manager 建 DATABASE_URL。
