"""Enrichment provider protocol, SQLite mock provider, and JSON fixture provider."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from vaudit.contracts.models import (
    CallHistoryEntry,
    CallRecord,
    Campaign,
    CaseRecord,
    CustomerProfile,
    EnrichmentSnapshot,
    canonical_json,
)

FaultHook = Callable[[str, str], str | None]


def compute_snapshot_id(
    customer: CustomerProfile,
    case: CaseRecord,
    campaign: Campaign,
    call_history: list[CallHistoryEntry],
) -> str:
    """Compute deterministic SHA-256 snapshot_id from canonical JSON of enrichment fields."""
    ordered_history = sorted(
        call_history,
        key=lambda entry: (entry.started_at.isoformat(), entry.call_id),
    )
    payload = {
        "customer": customer.model_dump(mode="json"),
        "case": case.model_dump(mode="json"),
        "campaign": campaign.model_dump(mode="json"),
        "call_history": [entry.model_dump(mode="json") for entry in ordered_history],
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _build_snapshot(
    customer: CustomerProfile,
    case: CaseRecord,
    campaign: Campaign,
    call_history: list[CallHistoryEntry],
) -> EnrichmentSnapshot:
    ordered_history = sorted(
        call_history,
        key=lambda entry: (entry.started_at.isoformat(), entry.call_id),
    )
    snapshot_id = compute_snapshot_id(customer, case, campaign, ordered_history)
    return EnrichmentSnapshot(
        snapshot_id=snapshot_id,
        customer=customer,
        case=case,
        campaign=campaign,
        call_history=ordered_history,
    )


@runtime_checkable
class EnrichmentProvider(Protocol):
    """Protocol for resolving per-call enrichment snapshots with reason codes."""

    def get(
        self,
        customer_id: str,
        case_id: str,
        campaign_id: str | None = None,
        *,
        call_id: str | None = None,
    ) -> tuple[EnrichmentSnapshot | None, str | None]: ...


class _CachedEnrichmentBase:
    """Shared per-run LRU cache (keyed by customer_id) and fault hook handling."""

    def __init__(
        self,
        *,
        cache_size: int = 1024,
        fault_hook: FaultHook | None = None,
    ) -> None:
        self._cache_size = max(0, cache_size)
        self._fault_hook = fault_hook
        self._cache: OrderedDict[
            str, tuple[str, str | None, EnrichmentSnapshot | None, str | None]
        ] = OrderedDict()
        self.cache_hits = 0
        self.cache_misses = 0

    def clear_cache(self) -> None:
        """Clear the per-run enrichment cache and reset hit/miss counters."""
        self._cache.clear()
        self.cache_hits = 0
        self.cache_misses = 0

    def get(
        self,
        customer_id: str,
        case_id: str,
        campaign_id: str | None = None,
        *,
        call_id: str | None = None,
    ) -> tuple[EnrichmentSnapshot | None, str | None]:
        """Fetch EnrichmentSnapshot for customer/case, returning (None, reason) on error."""
        _ = call_id
        if self._cache_size > 0 and customer_id in self._cache:
            c_case_id, c_camp_id, snap, reason = self._cache[customer_id]
            if (snap is None and reason == "customer_not_found") or (
                c_case_id == case_id
                and (campaign_id is None or c_camp_id == campaign_id)
            ):
                self._cache.move_to_end(customer_id)
                self.cache_hits += 1
                return snap, reason

        self.cache_misses += 1

        if self._fault_hook is not None:
            try:
                hook_reason = self._fault_hook(customer_id, case_id)
            except TimeoutError as exc:
                return None, f"timeout: {exc}" if str(exc) else "timeout"
            except Exception as exc:
                return None, f"enrichment_error: {exc}"
            if hook_reason:
                return None, hook_reason

        snap, reason = self._fetch(customer_id, case_id, campaign_id)
        is_transient = reason is not None and (
            reason.startswith("timeout") or reason.startswith("enrichment_error")
        )
        if self._cache_size > 0 and not is_transient:
            self._cache[customer_id] = (case_id, campaign_id, snap, reason)
            self._cache.move_to_end(customer_id)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)

        return snap, reason

    def enrich(self, call: CallRecord) -> EnrichmentSnapshot | None:
        """Convenience adapter matching the Phase 1 EnrichmentProvider.enrich(call) signature."""
        snap, _ = self.get(
            call.customer_id,
            call.case_id,
            call.campaign_id,
            call_id=call.call_id,
        )
        return snap

    def _fetch(
        self,
        customer_id: str,
        case_id: str,
        campaign_id: str | None,
    ) -> tuple[EnrichmentSnapshot | None, str | None]:
        raise NotImplementedError


class MockSQLiteProvider(_CachedEnrichmentBase):
    """Enrichment provider reading from SQLite sources.db (sources_schema.sql)."""

    def __init__(
        self,
        db_path: Path | str,
        *,
        timeout_s: float = 5.0,
        cache_size: int = 1024,
        fault_hook: FaultHook | None = None,
    ) -> None:
        super().__init__(cache_size=cache_size, fault_hook=fault_hook)
        path = Path(db_path)
        if not path.is_file():
            raise FileNotFoundError(f"Enrichment SQLite DB not found: {path}")
        self._db_path = path
        self._timeout_s = timeout_s
        self._conn = sqlite3.connect(
            f"file:{path.resolve()}?mode=ro",
            uri=True,
            timeout=timeout_s,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    def __enter__(self) -> MockSQLiteProvider:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _fetch(
        self,
        customer_id: str,
        case_id: str,
        campaign_id: str | None,
    ) -> tuple[EnrichmentSnapshot | None, str | None]:
        try:
            cust_row = self._conn.execute(
                """
                SELECT customer_id, name, phone, timezone, preferred_language,
                       dnd, opted_out, opted_out_at, vulnerability_flag
                FROM customers
                WHERE customer_id = ?
                """,
                (customer_id,),
            ).fetchone()
            if cust_row is None:
                return None, "customer_not_found"

            case_row = self._conn.execute(
                """
                SELECT case_id, customer_id, product, outstanding, emi_amount,
                       overdue_amount, late_fee, due_date, last_payment_date, stage
                FROM cases
                WHERE case_id = ? AND customer_id = ?
                """,
                (case_id, customer_id),
            ).fetchone()
            if case_row is None:
                return None, "case_not_found"

            if campaign_id is not None:
                camp_row = self._conn.execute(
                    """
                    SELECT campaign_id, lender_name, category, purpose_keywords
                    FROM campaigns
                    WHERE campaign_id = ?
                    """,
                    (campaign_id,),
                ).fetchone()
            else:
                camp_row = self._conn.execute(
                    """
                    SELECT campaign_id, lender_name, category, purpose_keywords
                    FROM campaigns
                    ORDER BY campaign_id ASC
                    LIMIT 1
                    """
                ).fetchone()
            if camp_row is None:
                return None, "campaign_not_found"

            hist_rows = self._conn.execute(
                """
                SELECT customer_id, call_id, started_at
                FROM call_history
                WHERE customer_id = ?
                ORDER BY started_at ASC, call_id ASC
                """,
                (customer_id,),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if "lock" in msg or "busy" in msg or "timeout" in msg:
                return None, f"timeout: {exc}"
            return None, f"enrichment_error: {exc}"

        customer = CustomerProfile.model_validate(
            {
                "customer_id": cust_row["customer_id"],
                "name": cust_row["name"],
                "phone": cust_row["phone"],
                "timezone": cust_row["timezone"],
                "preferred_language": cust_row["preferred_language"],
                "dnd": bool(cust_row["dnd"]),
                "opted_out": bool(cust_row["opted_out"]),
                "opted_out_at": cust_row["opted_out_at"],
                "vulnerability_flag": bool(cust_row["vulnerability_flag"]),
            }
        )
        case = CaseRecord.model_validate(dict(case_row))
        raw_kw = camp_row["purpose_keywords"]
        keywords = json.loads(raw_kw) if isinstance(raw_kw, str) else list(raw_kw or [])
        campaign = Campaign.model_validate(
            {
                "campaign_id": camp_row["campaign_id"],
                "lender_name": camp_row["lender_name"],
                "category": camp_row["category"],
                "purpose_keywords": keywords,
            }
        )
        history = [CallHistoryEntry.model_validate(dict(row)) for row in hist_rows]
        return _build_snapshot(customer, case, campaign, history), None


class JsonFixtureProvider(_CachedEnrichmentBase):
    """In-memory enrichment provider backed by a JSON fixture (e.g. data/golden/sources.json)."""

    def __init__(
        self,
        sources_path: Path | str,
        *,
        cache_size: int = 1024,
        fault_hook: FaultHook | None = None,
    ) -> None:
        super().__init__(cache_size=cache_size, fault_hook=fault_hook)
        path = Path(sources_path)
        if not path.is_file():
            raise FileNotFoundError(f"Enrichment fixture not found: {path}")

        data = json.loads(path.read_text(encoding="utf-8"))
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

    def _fetch(
        self,
        customer_id: str,
        case_id: str,
        campaign_id: str | None,
    ) -> tuple[EnrichmentSnapshot | None, str | None]:
        customer = self._customers.get(customer_id)
        if customer is None:
            return None, "customer_not_found"

        case = self._cases.get(case_id)
        if case is None or case.customer_id != customer_id:
            return None, "case_not_found"

        if campaign_id is not None:
            campaign = self._campaigns.get(campaign_id)
        elif self._campaigns:
            first_id = min(self._campaigns)
            campaign = self._campaigns[first_id]
        else:
            campaign = None

        if campaign is None:
            return None, "campaign_not_found"

        history = list(self._call_history.get(customer_id, ()))
        return _build_snapshot(customer, case, campaign, history), None
