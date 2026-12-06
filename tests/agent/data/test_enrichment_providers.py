"""Tests for WS3.1 enrichment providers, LRU cache, deterministic snapshot_id, and faults."""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

import pytest

from vaudit.contracts.models import CallRecord
from vaudit.enrich import (
    EnrichmentProvider,
    JsonFixtureProvider,
    MockSQLiteProvider,
)
from vaudit.synth.entities import generate_entities, write_sources_db


def _build_golden_sqlite_db(tmp_path: Path) -> Path:
    """Populate a SQLite sources.db matching data/golden/sources.json using sources_schema.sql."""
    import json

    schema_sql = Path("src/vaudit/store/sources_schema.sql").read_text(encoding="utf-8")
    sources = json.loads(Path("data/golden/sources.json").read_text(encoding="utf-8"))
    db_path = tmp_path / "sources.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(schema_sql)
        with conn:
            conn.executemany(
                "INSERT INTO campaigns (campaign_id, lender_name, category, purpose_keywords) "
                "VALUES (?, ?, ?, ?)",
                [
                    (
                        c["campaign_id"],
                        c["lender_name"],
                        c["category"],
                        json.dumps(c["purpose_keywords"]),
                    )
                    for c in sources["campaigns"]
                ],
            )
            conn.executemany(
                "INSERT INTO customers (customer_id, name, phone, timezone, preferred_language, "
                "dnd, opted_out, opted_out_at, vulnerability_flag) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        c["customer_id"],
                        c["name"],
                        c["phone"],
                        c["timezone"],
                        c["preferred_language"],
                        int(c["dnd"]),
                        int(c["opted_out"]),
                        c["opted_out_at"],
                        int(c["vulnerability_flag"]),
                    )
                    for c in sources["customers"]
                ],
            )
            conn.executemany(
                "INSERT INTO cases (case_id, customer_id, product, outstanding, emi_amount, "
                "overdue_amount, late_fee, due_date, last_payment_date, stage) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        c["case_id"],
                        c["customer_id"],
                        c["product"],
                        c["outstanding"],
                        c["emi_amount"],
                        c["overdue_amount"],
                        c["late_fee"],
                        c["due_date"],
                        c["last_payment_date"],
                        c["stage"],
                    )
                    for c in sources["cases"]
                ],
            )
    finally:
        conn.close()
    return db_path


def test_sqlite_and_json_providers_produce_identical_snapshot_id(tmp_path: Path) -> None:
    db_path = _build_golden_sqlite_db(tmp_path)
    json_prov = JsonFixtureProvider("data/golden/sources.json")
    with MockSQLiteProvider(db_path) as sql_prov:
        assert isinstance(json_prov, EnrichmentProvider)
        assert isinstance(sql_prov, EnrichmentProvider)

        snap_json, reason_json = json_prov.get("CUST-10001", "LN-100001", "COLL-DEC-W1")
        snap_sql, reason_sql = sql_prov.get("CUST-10001", "LN-100001", "COLL-DEC-W1")

        assert reason_json is None
        assert reason_sql is None
        assert snap_json is not None and snap_sql is not None
        assert len(snap_sql.snapshot_id) == 64
        assert snap_sql.snapshot_id == snap_json.snapshot_id
        assert snap_sql.customer.name == "Rohan Sharma"
        assert snap_sql.case.outstanding == 12450.0


def test_provider_lru_cache_hit_and_eviction(tmp_path: Path) -> None:
    db_path = _build_golden_sqlite_db(tmp_path)
    with MockSQLiteProvider(db_path, cache_size=2) as prov:
        s1, r1 = prov.get("CUST-10001", "LN-100001", "COLL-DEC-W1")
        assert s1 is not None and r1 is None
        assert prov.cache_misses == 1 and prov.cache_hits == 0

        # Second fetch for CUST-10001 hits cache
        s1_again, _ = prov.get("CUST-10001", "LN-100001", "COLL-DEC-W1")
        assert s1_again == s1
        assert prov.cache_hits == 1 and prov.cache_misses == 1

        # Fetch CUST-10002 (cache now [CUST-10001, CUST-10002])
        prov.get("CUST-10002", "LN-100002", "COLL-DEC-W1")
        assert prov.cache_misses == 2

        # Touch CUST-10001 so CUST-10002 becomes LRU
        prov.get("CUST-10001", "LN-100001", "COLL-DEC-W1")
        assert prov.cache_hits == 2

        # Fetch CUST-10003 -> evicts CUST-10002, keeps CUST-10001
        prov.get("CUST-10003", "LN-100003", "COLL-DEC-W1")
        assert prov.cache_misses == 3

        # CUST-10001 is still cached
        prov.get("CUST-10001", "LN-100001", "COLL-DEC-W1")
        assert prov.cache_hits == 3

        # CUST-10002 was evicted -> miss
        prov.get("CUST-10002", "LN-100002", "COLL-DEC-W1")
        assert prov.cache_misses == 4

        prov.clear_cache()
        assert prov.cache_hits == 0 and prov.cache_misses == 0


def test_missing_records_and_simulated_timeout(tmp_path: Path) -> None:
    db_path = _build_golden_sqlite_db(tmp_path)
    with MockSQLiteProvider(db_path) as prov:
        snap, reason = prov.get("CUST-NOPE", "LN-100001", "COLL-DEC-W1")
        assert snap is None and reason == "customer_not_found"

        snap, reason = prov.get("CUST-10001", "LN-NOPE", "COLL-DEC-W1")
        assert snap is None and reason == "case_not_found"

        snap, reason = prov.get("CUST-10001", "LN-100001", "CAMP-NOPE")
        assert snap is None and reason == "campaign_not_found"

    # Simulated timeout via fault_hook should not poison future non-faulted cache lookups.
    should_fail = True

    def fault_hook(_cust: str, _case: str) -> str | None:
        if should_fail:
            raise TimeoutError("db_read_timeout")
        return None

    prov_faulty = JsonFixtureProvider("data/golden/sources.json", fault_hook=fault_hook)
    snap, reason = prov_faulty.get("CUST-10001", "LN-100001", "COLL-DEC-W1")
    assert snap is None
    assert reason == "timeout: db_read_timeout"

    should_fail = False
    snap2, reason2 = prov_faulty.get("CUST-10001", "LN-100001", "COLL-DEC-W1")
    assert snap2 is not None and reason2 is None


def test_sqlite_provider_reads_synth_generated_db(tmp_path: Path) -> None:
    store = generate_entities(n_customers=5, seed=99)
    db_path = tmp_path / "synth_sources.db"
    write_sources_db(store, db_path)

    cust = store.customers[0]
    case = store.cases_by_customer[cust.customer_id][0]
    camp = store.campaigns[0]

    with MockSQLiteProvider(db_path) as prov:
        snap, reason = prov.get(cust.customer_id, case.case_id, camp.campaign_id)
        assert reason is None
        assert snap is not None
        assert snap.customer.customer_id == cust.customer_id
        assert snap.case.case_id == case.case_id
        assert isinstance(snap.case.due_date, dt.date)

        g01 = CallRecord.model_validate_json(
            Path("data/golden/G01.json").read_text(encoding="utf-8")
        )
        assert prov.enrich(g01) is None  # golden IDs absent in synth DB


def test_missing_provider_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        MockSQLiteProvider(tmp_path / "does_not_exist.db")
    with pytest.raises(FileNotFoundError):
        JsonFixtureProvider(tmp_path / "does_not_exist.json")
