CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  manifest JSON NOT NULL
);

CREATE TABLE IF NOT EXISTS ingested (
  call_id TEXT NOT NULL,
  run_id TEXT NOT NULL,
  ingested_at TEXT NOT NULL,
  PRIMARY KEY (call_id, run_id)
);

CREATE TABLE IF NOT EXISTS reports (
  call_id TEXT NOT NULL,
  catalogue_version TEXT NOT NULL,
  report_id TEXT NOT NULL,
  verdict TEXT NOT NULL,
  review_priority TEXT,
  va_id TEXT NOT NULL,
  bot_version TEXT NOT NULL,
  language TEXT NOT NULL,
  call_date TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  report JSON NOT NULL,
  created_at TEXT NOT NULL,
  PRIMARY KEY (call_id, catalogue_version)
);

CREATE TABLE IF NOT EXISTS results (
  call_id TEXT NOT NULL,
  catalogue_version TEXT NOT NULL,
  policy_id TEXT NOT NULL,
  check_type TEXT NOT NULL,
  status TEXT NOT NULL,
  severity TEXT NOT NULL,
  confidence REAL NOT NULL,
  detector TEXT NOT NULL,
  PRIMARY KEY (call_id, catalogue_version, policy_id)
);

CREATE TABLE IF NOT EXISTS alerts (
  alert_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  call_id TEXT,
  policy_id TEXT NOT NULL,
  va_id TEXT NOT NULL,
  bot_version TEXT NOT NULL,
  ingested_at TEXT NOT NULL,
  raised_at TEXT NOT NULL,
  latency_ms REAL NOT NULL,
  message TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_queue (
  call_id TEXT PRIMARY KEY,
  priority TEXT NOT NULL,
  reasons JSON NOT NULL,
  status TEXT NOT NULL,
  label JSON
);

CREATE TABLE IF NOT EXISTS dlq (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  call_id TEXT,
  raw_ref TEXT NOT NULL DEFAULT '',
  reason_code TEXT NOT NULL,
  detail TEXT NOT NULL,
  attempts INTEGER NOT NULL,
  at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_results_policy ON results (policy_id, status);
CREATE INDEX IF NOT EXISTS ix_reports_agent ON reports (va_id, bot_version, call_date);
