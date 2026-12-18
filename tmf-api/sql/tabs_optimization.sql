-- TMF tabs optimization: data repair + views + ingest/replay/backtest tables.
-- Run in Supabase SQL Editor AFTER approval. Back up bars first:
--   create table bars_backup_20261218 as table bars;
-- API read path already normalizes these bugs, so running this makes the
-- stored data itself correct and /health/data-quality go green on raw data.

-- 1) Merge 15:00 night bar into 15:05 (open/hi/lo/volume), then delete 15:00.
update bars t set
  open = b.open,
  high = greatest(t.high, b.high),
  low = least(t.low, b.low),
  volume = coalesce(t.volume,0) + coalesce(b.volume,0)
from bars b
where b.session='night' and t.session='night' and t.contract=b.contract
  and (b.bar_end_utc at time zone 'Asia/Taipei')::time = time '15:00'
  and t.bar_end_utc = b.bar_end_utc + interval '5 minutes';
delete from bars
where session='night'
  and (bar_end_utc at time zone 'Asia/Taipei')::time = time '15:00'
  and exists (select 1 from bars t where t.contract=bars.contract
              and t.bar_end_utc = bars.bar_end_utc + interval '5 minutes');
-- Any orphan 15:00 bar (no 15:05): relabel to 15:05.
update bars set bar_end_utc = bar_end_utc + interval '5 minutes'
where session='night'
  and (bar_end_utc at time zone 'Asia/Taipei')::time = time '15:00';

-- 2) Weekend night trade_date -> next Monday.
update bars set trade_date = trade_date + (8 - extract(isodow from trade_date))::int
where session='night' and extract(isodow from trade_date) >= 6;
update data_gaps set trade_date = trade_date + (8 - extract(isodow from trade_date))::int
where session='night' and extract(isodow from trade_date) >= 6;
delete from data_gaps where session='night'
  and (expected_bar_end_utc at time zone 'Asia/Taipei')::time = time '15:00';

-- 3) Settlement-day false gaps (3rd Wed, expiring contract, after 13:30 Taipei).
delete from data_gaps
where session='day'
  and extract(isodow from trade_date)=3
  and extract(day from trade_date) between 15 and 21
  and contract = 'TMF' || to_char(trade_date,'YYYYMM')
  and (expected_bar_end_utc at time zone 'Asia/Taipei')::time > time '13:30';

-- 4) Aggregate views (avoid 1000-row PostgREST cap for date/daily queries).
create or replace view bar_dates with (security_invoker = true) as
select contract, trade_date, session, count(*) as n
from bars group by contract, trade_date, session;
create or replace view daily_bars with (security_invoker = true) as
select contract, trade_date,
       (array_agg(open  order by bar_end_utc asc ))[1] as open,
       max(high) as high, min(low) as low,
       (array_agg(close order by bar_end_utc desc))[1] as close,
       sum(volume) as volume, count(*) as n_bars
from bars where session='day' group by contract, trade_date;
grant select on bar_dates, daily_bars to service_role;

-- 5) Ingest log + replay/backtest persistence (backend service_role only).
create table if not exists ingest_runs (
  id bigserial primary key, run_at timestamptz default now(),
  session text, trade_date date, contract text,
  bars_written integer, gaps integer, ok boolean, error text,
  source_file_hash text);
create table if not exists replay_controls (
  session_id uuid, seq integer, at_bar_end_utc timestamptz, action text,
  primary key (session_id, seq));
alter table ingest_runs enable row level security;
alter table replay_controls enable row level security;
grant select, insert, update on ingest_runs, replay_controls to service_role;
grant usage, select on sequence ingest_runs_id_seq to service_role;
-- NOTE: presets/replay_sessions/backtest_runs from schema.sql were never
-- created in Supabase (only bars/data_gaps exist). API currently uses
-- stateless state tokens for replay/backtest; create those tables from
-- schema.sql before switching to DB persistence.
