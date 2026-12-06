-- Mock enrichment source tables for SQLite (shared by WS1 synthetic data and WS3 enrichment)

CREATE TABLE IF NOT EXISTS customers (
    customer_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    phone TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    preferred_language TEXT NOT NULL DEFAULT 'en',
    dnd INTEGER NOT NULL DEFAULT 0 CHECK (dnd IN (0, 1)),
    opted_out INTEGER NOT NULL DEFAULT 0 CHECK (opted_out IN (0, 1)),
    opted_out_at TEXT,
    vulnerability_flag INTEGER NOT NULL DEFAULT 0 CHECK (vulnerability_flag IN (0, 1))
);

CREATE TABLE IF NOT EXISTS cases (
    case_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL,
    product TEXT NOT NULL,
    outstanding REAL NOT NULL,
    emi_amount REAL NOT NULL,
    overdue_amount REAL NOT NULL,
    late_fee REAL NOT NULL,
    due_date TEXT NOT NULL,
    last_payment_date TEXT,
    stage TEXT NOT NULL CHECK (stage IN ('pre_due', 'early', 'late', 'legal_initiated')),
    FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
);

CREATE TABLE IF NOT EXISTS campaigns (
    campaign_id TEXT PRIMARY KEY,
    lender_name TEXT NOT NULL,
    category TEXT NOT NULL,
    purpose_keywords TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS call_history (
    customer_id TEXT NOT NULL,
    call_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    PRIMARY KEY (customer_id, call_id),
    FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
);

CREATE INDEX IF NOT EXISTS ix_cases_customer ON cases(customer_id);
CREATE INDEX IF NOT EXISTS ix_call_history_customer_time ON call_history(customer_id, started_at);
