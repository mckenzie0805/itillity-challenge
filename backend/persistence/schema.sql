-- backend/persistence/schema.sql
-- Long-term memory schema for the Itility Ops Center.
-- All CREATE TABLE statements are idempotent (IF NOT EXISTS).
-- Run via db.migrate() on every startup.

CREATE TABLE IF NOT EXISTS decisions (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  ts             TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  thread_id      TEXT NOT NULL,
  operator_id    TEXT NOT NULL DEFAULT 'default',
  ipc_id         TEXT NOT NULL,
  proposed_action JSON NOT NULL,
  -- proposed_action format: {"type":"downsize","from_mhz":5600,"to_mhz":2400}
  status         TEXT NOT NULL CHECK(status IN ('approved','rejected','adjusted')),
  operator_note  TEXT
);

CREATE TABLE IF NOT EXISTS preferences (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  operator_id TEXT NOT NULL DEFAULT 'default',
  rule        TEXT NOT NULL CHECK(rule IN (
    'min_cpu_mhz','min_headroom_pct','skip_factory','skip_ipc','prefer_action'
  )),
  scope       JSON NOT NULL,
  -- scope examples: {"value":2400} / {"factory":5} / {"ipc_id":"ITLT4301"}
  reason      TEXT,
  -- UPSERT key: operator_id + rule + JSON(scope). We enforce uniqueness at
  -- the application layer (db.upsert_preference) rather than a UNIQUE index
  -- because SQLite JSON comparison is not index-friendly.
  UNIQUE(operator_id, rule, scope)
);

CREATE TABLE IF NOT EXISTS fleet_snapshots (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  ts      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  payload JSON NOT NULL
  -- payload: {"bucket_counts":{...},"factory_counts":{...},"date_range":[...]}
);
