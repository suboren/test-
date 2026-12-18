-- Supabase Postgres schema (Phase 1). Run in Supabase SQL editor.
create extension if not exists pgcrypto;
create table if not exists bars (
  contract text not null, interval text not null default '5m',
  session text not null check (session in ('day','night')),
  trade_date date not null, bar_end_utc timestamptz not null,
  open numeric not null, high numeric not null, low numeric not null, close numeric not null,
  volume integer, source text not null, source_hash text not null,
  primary key (contract, interval, bar_end_utc));
create index if not exists bars_lookup on bars (contract, trade_date, session);
create table if not exists data_gaps (
  contract text, trade_date date, session text,
  expected_bar_end_utc timestamptz, detected_at timestamptz default now(),
  primary key (contract, expected_bar_end_utc));
create table if not exists presets (
  id uuid primary key default gen_random_uuid(), name text not null,
  version integer not null, config jsonb not null,
  created_at timestamptz default now(), unique (name, version));
create table if not exists replay_sessions (
  id uuid primary key default gen_random_uuid(), owner uuid not null,
  created_at timestamptz default now(), contract text, trade_date date, session text,
  preset_id uuid references presets(id), config jsonb not null,
  cursor integer not null default 0, state jsonb not null,
  mode text not null default 'observe');
create table if not exists replay_events (
  session_id uuid references replay_sessions(id), seq integer,
  bar_end_utc timestamptz, event text, reason text, payload jsonb,
  primary key (session_id, seq));
create table if not exists backtest_runs (
  id uuid primary key default gen_random_uuid(), owner uuid not null,
  created_at timestamptz default now(), date_from date, date_to date, sessions text[],
  split text check (split in ('tune','validate','all')),
  preset_id uuid references presets(id), config jsonb, data_sources jsonb,
  sample_days integer, sufficient boolean, summary jsonb, trades jsonb, equity_curve jsonb);
-- RLS: frontend never connects directly; only backend service role.
alter table bars enable row level security;
alter table data_gaps enable row level security;
alter table presets enable row level security;
alter table replay_sessions enable row level security;
alter table replay_events enable row level security;
alter table backtest_runs enable row level security;
create policy bars_public_read on bars for select using (true);
create policy gaps_public_read on data_gaps for select using (true);
-- presets/replay/backtest: owner-only (Phase 2 auth)
create policy presets_owner on presets for all using (auth.uid() is not null);
create policy replay_owner on replay_sessions for all using (owner = auth.uid());
create policy events_owner on replay_events for all using (
  exists (select 1 from replay_sessions s where s.id = session_id and s.owner = auth.uid()));
create policy backtest_owner on backtest_runs for all using (owner = auth.uid());
