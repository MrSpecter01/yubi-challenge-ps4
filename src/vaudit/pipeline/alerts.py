"""Fast-lane S1 alerting, injectable Clock, and review queue helpers."""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable

from vaudit.contracts.models import (
    Alert,
    AlertKind,
    CheckResult,
    CheckStatus,
    Report,
    ReviewItem,
    ReviewPriority,
    Severity,
)
from vaudit.normalise.mask import mask_text
from vaudit.store.db import AuditStore

logger = logging.getLogger(__name__)


@runtime_checkable
class Clock(Protocol):
    """Injectable UTC clock for deterministic alert latency tests."""

    def now(self) -> dt.datetime: ...


class SystemClock:
    """Default wall-clock returning timezone-aware UTC timestamps."""

    def now(self) -> dt.datetime:
        return dt.datetime.now(dt.UTC)


class FixedClock:
    """Deterministic clock returning a fixed or advancing timestamp for tests."""

    def __init__(self, current: dt.datetime, step: dt.timedelta | None = None) -> None:
        self._current = current
        self._step = step or dt.timedelta(0)
        self._lock = threading.Lock()

    def now(self) -> dt.datetime:
        with self._lock:
            ts = self._current
            self._current = self._current + self._step
            return ts

    def advance(self, delta: dt.timedelta) -> None:
        with self._lock:
            self._current = self._current + delta


@runtime_checkable
class AlertSink(Protocol):
    """Destination for emitted alerts."""

    def emit(self, alert: Alert) -> None: ...


class CompositeAlertSink:
    """Writes alerts to SQLite, out/alerts.jsonl, and logs a console summary."""

    def __init__(
        self,
        store: AuditStore,
        alerts_jsonl_path: Path | str,
        *,
        console_fn: Callable[[str], None] | None = None,
    ) -> None:
        self._store = store
        self._jsonl_path = Path(alerts_jsonl_path)
        self._jsonl_path.parent.mkdir(parents=True, exist_ok=True)
        self._console_fn = console_fn
        self._lock = threading.Lock()
        self.emitted_count = 0

    def emit(self, alert: Alert) -> None:
        masked_message, _ = mask_text(alert.message)
        if masked_message != alert.message:
            alert = alert.model_copy(update={"message": masked_message})
        self._store.insert_alert(alert)
        line = alert.model_dump_json()
        summary = (
            f"[ALERT {alert.kind.value}] call_id={alert.call_id} "
            f"policies={alert.policy_id} va={alert.va_id} "
            f"latency_ms={alert.latency_ms:.3f}: {alert.message}"
        )
        with self._lock:
            with self._jsonl_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            self.emitted_count += 1
        if self._console_fn is not None:
            self._console_fn(summary)
        else:
            logger.warning(summary)


def s1_violations(results: Sequence[CheckResult]) -> list[CheckResult]:
    """Return all S1 violation results."""
    return [
        r
        for r in results
        if r.status == CheckStatus.VIOLATION and r.severity == Severity.S1
    ]


def build_s1_alert(
    *,
    call_id: str,
    va_id: str,
    bot_version: str,
    s1_results: Sequence[CheckResult],
    ingested_at: dt.datetime,
    clock: Clock,
) -> Alert:
    """Build a single fast-lane Alert covering all S1 violations for a call."""
    if not s1_results:
        raise ValueError("build_s1_alert requires at least one S1 violation result")
    raised_at = clock.now()
    latency_ms = round(max(0.0, (raised_at - ingested_at).total_seconds() * 1000.0), 3)
    sorted_results = sorted(s1_results, key=lambda r: r.policy_id)
    policies = ",".join(r.policy_id for r in sorted_results)
    details = "; ".join(f"{r.policy_id}: {r.reason}" for r in sorted_results)
    masked_message, _ = mask_text(f"S1 policy violations [{policies}]: {details}")
    return Alert(
        alert_id=f"ALT-{call_id}-S1",
        kind=AlertKind.S1_FINDING,
        call_id=call_id,
        policy_id=policies,
        va_id=va_id,
        bot_version=bot_version,
        ingested_at=ingested_at,
        raised_at=raised_at,
        latency_ms=latency_ms,
        message=masked_message,
    )


def should_qa_sample(call_id: str, qa_rate: float = 0.01) -> bool:
    """Deterministically sample a call for QA review based on call_id hash."""
    if qa_rate <= 0.0:
        return False
    if qa_rate >= 1.0:
        return True
    digest = hashlib.sha256(call_id.encode("utf-8")).hexdigest()[:8]
    unit = int(digest, 16) / 0xFFFFFFFF
    return unit < qa_rate


def build_review_item(report: Report, *, qa_rate: float = 0.01) -> ReviewItem | None:
    """Create a ReviewItem for flagged reports or 1% deterministic QA sample."""
    if report.review_required and report.review_priority is not None:
        reasons = [
            f"{r.policy_id}: {r.status.value}"
            for r in report.results
            if r.status
            in {
                CheckStatus.VIOLATION,
                CheckStatus.NEEDS_REVIEW,
                CheckStatus.NOT_EVALUATED,
            }
        ]
        return ReviewItem(
            call_id=report.call_id,
            priority=report.review_priority,
            reasons=reasons,
        )

    if should_qa_sample(report.call_id, qa_rate=qa_rate):
        return ReviewItem(
            call_id=report.call_id,
            priority=ReviewPriority.P3,
            reasons=["qa_sample"],
        )

    return None
