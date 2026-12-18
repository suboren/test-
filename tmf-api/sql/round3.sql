-- TMF round-3 (2026-12-19): ci_runs + ingest_runs status.
-- Run in Supabase SQL Editor AFTER approval. ingest_runs already exists
-- (tabs_optimization.sql) with ok boolean; add status, keep ok for compat.

create table if not exists ci_runs (
  id bigserial primary key, run_at timestamptz default now(),
  commit_sha text, passed integer, failed integer, total integer);
alter table ci_runs enable row level security;
grant select, insert on ci_runs to service_role;
grant usage, select on sequence ci_runs_id_seq to service_role;

alter table ingest_runs add column if not exists status text
  check (status in ('ok','holiday','partial','failed'));
-- backfill from ok flag where status is null
update ingest_runs set status = case when ok then 'ok' else 'failed' end
where status is null and ok is not null;
grant select, insert, update on ingest_runs to service_role;

-- ingest job writes bars/gaps as service_role (read grant existed already)
grant select, insert, update on bars, data_gaps to service_role;
