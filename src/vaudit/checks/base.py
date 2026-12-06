"""Check interface, clock abstraction, and immutable AuditContext."""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Literal, Protocol, runtime_checkable

from vaudit.catalogue.loader import Catalogue
from vaudit.contracts.models import (
    CheckResult,
    EnrichmentSnapshot,
    InteractionRecord,
    Policy,
)


@runtime_checkable
class Clock(Protocol):
    """Injectable clock interface for deterministic time and SLA tests."""

    def now(self) -> dt.datetime: ...


class SystemClock:
    """Default wall-clock implementation using UTC."""

    def now(self) -> dt.datetime:
        return dt.datetime.now(dt.UTC)


@dataclass(frozen=True, slots=True)
class AuditContext:
    """Immutable per-call context passed to every check stage."""

    interaction: InteractionRecord
    catalogue: Catalogue
    enrichment: EnrichmentSnapshot | None = None
    run_config: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    clock: Clock = field(default_factory=SystemClock)
    transcript_unreliable: bool = False


@runtime_checkable
class Check(Protocol):
    """Protocol implemented by all policy detectors."""

    policy_id: str
    check_type: Literal["H", "D", "J"]
    needs_enrichment: bool

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult: ...
