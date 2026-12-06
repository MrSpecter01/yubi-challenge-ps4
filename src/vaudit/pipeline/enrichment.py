"""Enrichment providers for VAudit."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable

from vaudit.contracts.models import (
    CallHistoryEntry,
    CallRecord,
    Campaign,
    CaseRecord,
    CustomerProfile,
    EnrichmentSnapshot,
)


@runtime_checkable
class EnrichmentProvider(Protocol):
    """Protocol for resolving per-call enrichment snapshots."""

    def enrich(self, call: CallRecord) -> EnrichmentSnapshot | None: ...


class JsonFixtureProvider:
    """In-memory enrichment provider backed by a JSON fixture (e.g. data/golden/sources.json)."""

    def __init__(self, sources_path: Path | str) -> None:
        path = Path(sources_path)
        if not path.is_file():
            raise FileNotFoundError(f"Enrichment fixture not found: {path}")

        raw_bytes = path.read_bytes()
        self._fixture_digest = hashlib.sha256(raw_bytes).hexdigest()[:12]
        data = json.loads(raw_bytes.decode("utf-8"))

        self._customers: dict[str, CustomerProfile] = {
            c["customer_id"]: CustomerProfile.model_validate(c)
            for c in data.get("customers", [])
        }
        self._cases: dict[str, CaseRecord] = {
            c["case_id"]: CaseRecord.model_validate(c)
            for c in data.get("cases", [])
        }
        self._campaigns: dict[str, Campaign] = {
            c["campaign_id"]: Campaign.model_validate(c)
            for c in data.get("campaigns", [])
        }
        self._call_history: dict[str, list[CallHistoryEntry]] = {}
        for entry_raw in data.get("call_history", []):
            entry = CallHistoryEntry.model_validate(entry_raw)
            self._call_history.setdefault(entry.customer_id, []).append(entry)

    def lookup_customer_name(self, customer_id: str) -> str | None:
        """Return customer name for customer_id if present in the fixture."""
        customer = self._customers.get(customer_id)
        return customer.name if customer is not None else None

    def enrich(self, call: CallRecord) -> EnrichmentSnapshot | None:
        """Return an EnrichmentSnapshot for call, or None if required records are missing."""
        customer = self._customers.get(call.customer_id)
        case = self._cases.get(call.case_id)
        campaign = self._campaigns.get(call.campaign_id)
        if customer is None or case is None or campaign is None:
            return None

        history = list(self._call_history.get(call.customer_id, ()))
        return EnrichmentSnapshot(
            snapshot_id=f"fixture:{self._fixture_digest}:{call.call_id}",
            customer=customer,
            case=case,
            campaign=campaign,
            call_history=history,
        )


class SqliteEnrichmentProvider:
    """Thread-safe SQLite enrichment provider backed by sources.db."""

    def __init__(self, db_path: Path | str) -> None:
        path = Path(db_path)
        if not path.is_file():
            raise FileNotFoundError(f"Enrichment database not found: {path}")

        self._db_path = path
        self._lock = threading.Lock()
        hasher = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                hasher.update(chunk)
        self._db_digest = hasher.hexdigest()[:12]

        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            rows = self._conn.execute("SELECT customer_id, name FROM customers").fetchall()
            self._customer_names: dict[str, str] = {
                str(r["customer_id"]): str(r["name"])
                for r in rows
                if r["customer_id"] and r["name"]
            }
        except sqlite3.Error:
            self._customer_names = {}

    def lookup_customer_name(self, customer_id: str) -> str | None:
        """Return customer name for customer_id if present in sources.db."""
        return self._customer_names.get(customer_id)

    def enrich(self, call: CallRecord) -> EnrichmentSnapshot | None:
        """Query customer, case, campaign, and call_history for call."""
        with self._lock:
            cust_row = self._conn.execute(
                "SELECT * FROM customers WHERE customer_id = ?",
                (call.customer_id,),
            ).fetchone()
            case_row = self._conn.execute(
                "SELECT * FROM cases WHERE case_id = ?",
                (call.case_id,),
            ).fetchone()
            camp_row = self._conn.execute(
                "SELECT * FROM campaigns WHERE campaign_id = ?",
                (call.campaign_id,),
            ).fetchone()
            if cust_row is None or case_row is None or camp_row is None:
                return None

            hist_rows = self._conn.execute(
                "SELECT customer_id, call_id, started_at FROM call_history "
                "WHERE customer_id = ? ORDER BY started_at ASC",
                (call.customer_id,),
            ).fetchall()

        customer = CustomerProfile(
            customer_id=cust_row["customer_id"],
            name=cust_row["name"],
            phone=cust_row["phone"],
            timezone=cust_row["timezone"],
            preferred_language=cust_row["preferred_language"],
            dnd=bool(cust_row["dnd"]),
            opted_out=bool(cust_row["opted_out"]),
            opted_out_at=(
                dt.datetime.fromisoformat(cust_row["opted_out_at"])
                if cust_row["opted_out_at"]
                else None
            ),
            vulnerability_flag=bool(cust_row["vulnerability_flag"]),
        )
        case = CaseRecord(
            case_id=case_row["case_id"],
            customer_id=case_row["customer_id"],
            product=case_row["product"],
            outstanding=float(case_row["outstanding"]),
            emi_amount=float(case_row["emi_amount"]),
            overdue_amount=float(case_row["overdue_amount"]),
            late_fee=float(case_row["late_fee"]),
            due_date=dt.date.fromisoformat(case_row["due_date"]),
            last_payment_date=(
                dt.date.fromisoformat(case_row["last_payment_date"])
                if case_row["last_payment_date"]
                else None
            ),
            stage=case_row["stage"],
        )
        campaign = Campaign(
            campaign_id=camp_row["campaign_id"],
            lender_name=camp_row["lender_name"],
            category=camp_row["category"],
            purpose_keywords=json.loads(camp_row["purpose_keywords"] or "[]"),
        )
        history = [
            CallHistoryEntry(
                customer_id=r["customer_id"],
                call_id=r["call_id"],
                started_at=dt.datetime.fromisoformat(r["started_at"]),
            )
            for r in hist_rows
        ]
        return EnrichmentSnapshot(
            snapshot_id=f"sqlite:{self._db_digest}:{call.call_id}",
            customer=customer,
            case=case,
            campaign=campaign,
            call_history=history,
        )

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def lookup_customer_name_from_paths(
    customer_id: str,
    candidates: Sequence[Path],
) -> str | None:
    """Look up a customer's name from candidate sources.db or sources.json paths."""
    if not customer_id:
        return None
    for cand in candidates:
        if not cand.is_file():
            continue
        if cand.suffix in {".db", ".sqlite", ".sqlite3"}:
            conn: sqlite3.Connection | None = None
            try:
                conn = sqlite3.connect(f"file:{cand.resolve()}?mode=ro", uri=True)
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT name FROM customers WHERE customer_id = ?",
                    (customer_id,),
                ).fetchone()
                if row is not None and row["name"]:
                    return str(row["name"])
            except sqlite3.Error:
                pass
            finally:
                if conn is not None:
                    conn.close()
        elif cand.suffix == ".json":
            try:
                raw = json.loads(cand.read_text(encoding="utf-8"))
                customers = raw.get("customers", []) if isinstance(raw, dict) else []
                for cust in customers:
                    if isinstance(cust, dict) and cust.get("customer_id") == customer_id:
                        name = str(cust.get("name", "")).strip()
                        if name:
                            return name
            except Exception:
                pass
    return None
