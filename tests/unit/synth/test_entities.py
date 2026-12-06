"""Unit tests for WS1.1 entity generation and SQLite mock sources."""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

from vaudit.synth.entities import (
    AGENTS,
    BOT_VERSIONS,
    generate_entities,
    write_sources_db,
)


def test_entities_counts_distributions_and_metadata() -> None:
    store = generate_entities(seed=42)
    assert len(store.customers) == 1500
    assert len(store.cases) >= 1500
    assert len(store.campaigns) >= 2
    assert any(c.lender_name == "ABC Finance" for c in store.campaigns)
    assert len(AGENTS) == 6
    assert {b.version for b in BOT_VERSIONS} == {"2.1.0", "2.2.0", "2.3.0"}
    bot_230 = next(b for b in BOT_VERSIONS if b.version == "2.3.0")
    assert bot_230.released_on == dt.date(2026, 12, 5)

    dnd_ratio = sum(1 for c in store.customers if c.dnd) / len(store.customers)
    opt_ratio = sum(1 for c in store.customers if c.opted_out) / len(store.customers)
    assert 0.02 <= dnd_ratio <= 0.04
    assert 0.01 <= opt_ratio <= 0.03
    assert all(c.timezone == "Asia/Kolkata" for c in store.customers)
    assert all(
        c.opted_out_at is not None for c in store.customers if c.opted_out
    )

    stages = {case.stage for case in store.cases}
    assert stages == {"pre_due", "early", "late", "legal_initiated"}
    assert len(store.call_history) > 100


def test_sources_db_deterministic_hash(tmp_path: Path) -> None:
    db1 = tmp_path / "run1" / "sources.db"
    db2 = tmp_path / "run2" / "sources.db"
    db3 = tmp_path / "run3" / "sources.db"

    s1 = generate_entities(seed=42)
    s2 = generate_entities(seed=42)
    s3 = generate_entities(seed=99)

    h1 = write_sources_db(s1, db1)
    h2 = write_sources_db(s2, db2)
    h3 = write_sources_db(s3, db3)

    assert h1 == h2
    assert db1.read_bytes() == db2.read_bytes()
    assert h1 != h3

    conn = sqlite3.connect(str(db1))
    try:
        cust_cnt = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        case_cnt = conn.execute("SELECT COUNT(*) FROM cases").fetchone()[0]
        camp_cnt = conn.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0]
        hist_cnt = conn.execute("SELECT COUNT(*) FROM call_history").fetchone()[0]
    finally:
        conn.close()

    assert cust_cnt == 1500
    assert case_cnt == len(s1.cases)
    assert camp_cnt == len(s1.campaigns)
    assert hist_cnt == len(s1.call_history)
