"""Error classification, bounded retries, DLQ codes, and seeded fault injection."""

from __future__ import annotations

import asyncio
import inspect
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

T = TypeVar("T")

MALFORMED_JSON = "MALFORMED_JSON"
SCHEMA_VALIDATION_FAILED = "SCHEMA_VALIDATION_FAILED"
ENRICHMENT_EXHAUSTED = "ENRICHMENT_EXHAUSTED"
JUDGE_TIMEOUT_EXHAUSTED = "JUDGE_TIMEOUT_EXHAUSTED"
UNEXPECTED_ERROR = "UNEXPECTED_ERROR"


class TransientError(Exception):
    """Retryable transient failure (timeouts, temporary upstream unavailability)."""


class EnrichmentTimeoutError(TransientError):
    """Transient timeout during enrichment lookup."""


class JudgeTimeoutError(TransientError):
    """Transient timeout during judge evaluation."""


class PermanentError(Exception):
    """Non-retryable permanent failure routed directly to the DLQ."""


class MalformedCallError(PermanentError):
    """Unparseable JSON or corrupted call payload."""


class SchemaValidationError(PermanentError):
    """Call payload failed Pydantic schema validation."""


def is_transient(exc: BaseException) -> bool:
    """Return True if exc is transient and eligible for retry."""
    if isinstance(exc, PermanentError):
        return False
    return isinstance(exc, TransientError | TimeoutError | asyncio.TimeoutError)


@dataclass(frozen=True, slots=True)
class FaultConfig:
    """Fault injection probabilities parsed from --faults."""

    malformed: float = 0.0
    enrich_fail: float = 0.0
    judge_timeout: float = 0.0
    dup: float = 0.0

    @property
    def enabled(self) -> bool:
        return any(
            rate > 0.0
            for rate in (self.malformed, self.enrich_fail, self.judge_timeout, self.dup)
        )


_FAULT_KEYS = frozenset({"malformed", "enrich_fail", "judge_timeout", "dup"})


def parse_faults(spec: str) -> FaultConfig:
    """Parse ``malformed=...,enrich_fail=...,judge_timeout=...,dup=...`` into FaultConfig."""
    stripped = spec.strip()
    if not stripped:
        return FaultConfig()

    values: dict[str, float] = {}
    for raw_part in stripped.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if "=" not in part:
            raise ValueError(f"Invalid fault specification {part!r}; expected key=rate")
        key, raw_rate = part.split("=", 1)
        key = key.strip()
        if key not in _FAULT_KEYS:
            raise ValueError(
                f"Unknown fault key {key!r}; expected one of {sorted(_FAULT_KEYS)}"
            )
        try:
            rate = float(raw_rate.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid fault rate for {key!r}: {raw_rate!r}") from exc
        if not (0.0 <= rate <= 1.0):
            raise ValueError(f"Fault rate for {key!r} must be in [0.0, 1.0], got {rate}")
        values[key] = rate

    return FaultConfig(**values)


class FaultInjector:
    """Seeded deterministic fault injector for testing and demo runs."""

    def __init__(self, config: FaultConfig | None = None, seed: int = 42) -> None:
        self.config = config or FaultConfig()
        self.seed = seed
        self._rng = random.Random(seed)
        self.injected_malformed = 0
        self.injected_duplicates = 0
        self.injected_enrich_failures = 0
        self.injected_judge_timeouts = 0

    def _draw(self, kind: str, call_id: str | None = None) -> float:
        if call_id is not None:
            return random.Random(f"{self.seed}:{kind}:{call_id}").random()
        return self._rng.random()

    def should_malform(self, call_id: str | None = None) -> bool:
        if self.config.malformed <= 0.0:
            return False
        hit = self._draw("malformed", call_id) < self.config.malformed
        if hit:
            self.injected_malformed += 1
        return hit

    def should_duplicate(self, call_id: str | None = None) -> bool:
        if self.config.dup <= 0.0:
            return False
        hit = self._draw("dup", call_id) < self.config.dup
        if hit:
            self.injected_duplicates += 1
        return hit

    def should_enrich_fail(self, call_id: str | None = None) -> bool:
        if self.config.enrich_fail <= 0.0:
            return False
        hit = self._draw("enrich_fail", call_id) < self.config.enrich_fail
        if hit:
            self.injected_enrich_failures += 1
        return hit

    def should_judge_timeout(self, call_id: str | None = None) -> bool:
        if self.config.judge_timeout <= 0.0:
            return False
        hit = self._draw("judge_timeout", call_id) < self.config.judge_timeout
        if hit:
            self.injected_judge_timeouts += 1
        return hit


async def retry_async(
    fn: Callable[[], T | Awaitable[T]],
    *,
    max_attempts: int = 3,
    base_backoff_ms: float = 10.0,
    max_backoff_ms: float = 100.0,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> tuple[T, int]:
    """Execute fn with exponential backoff for transient errors.

    Returns ``(value, attempts_used)``. Permanent errors fail on attempt 1.
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts must be >= 1, got {max_attempts}")

    for attempt in range(1, max_attempts + 1):
        try:
            outcome = fn()
            if inspect.isawaitable(outcome):
                value = await outcome
            else:
                value = outcome
            return value, attempt
        except Exception as exc:
            if not is_transient(exc) or attempt >= max_attempts:
                raise
            delay_ms = min(max_backoff_ms, base_backoff_ms * (2 ** (attempt - 1)))
            if delay_ms > 0.0:
                await sleep_fn(delay_ms / 1000.0)

    raise AssertionError("unreachable")  # pragma: no cover
