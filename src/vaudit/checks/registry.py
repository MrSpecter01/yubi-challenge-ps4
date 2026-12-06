"""Check registry and policy execution dispatcher."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any, TypeVar

from vaudit.catalogue.loader import Catalogue
from vaudit.checks.base import AuditContext, Check
from vaudit.contracts.models import (
    CheckResult,
    CheckStatus,
    Policy,
    PolicyStatus,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

_REGISTRY: dict[str, Check] = {}


def _resolve_check_instance(target: Any, policy_id: str) -> Check:
    instance = target() if isinstance(target, type) else target
    if not hasattr(instance, "run") or not callable(instance.run):
        raise TypeError(f"Registered check for {policy_id!r} must implement a callable run()")
    return instance  # type: ignore[return-value]


def register(policy_id: str) -> Callable[[T], T]:
    """Decorator registering a Check class or instance for a policy ID."""

    def decorator(target: T) -> T:
        instance = _resolve_check_instance(target, policy_id)
        _REGISTRY[policy_id] = instance
        return target

    return decorator


def get_check(policy_id: str) -> Check | None:
    """Return the registered Check for policy_id, or None."""
    return _REGISTRY.get(policy_id)


def list_registered() -> dict[str, Check]:
    """Return a shallow copy of the current check registry."""
    return dict(_REGISTRY)


def clear_registry() -> None:
    """Clear all registered checks (for isolated unit tests)."""
    _REGISTRY.clear()


def _synthetic_result(
    policy: Policy,
    *,
    status: CheckStatus,
    reason: str,
    detector: str = "registry",
    latency_ms: float = 0.0,
) -> CheckResult:
    return CheckResult(
        policy_id=policy.id,
        check_type=policy.type,
        status=status,
        severity=policy.severity,
        confidence=1.0,
        evidence=[],
        reason=reason,
        detector=detector,
        model=None,
        latency_ms=latency_ms,
    )


def run_applicable(ctx: AuditContext, catalogue: Catalogue) -> list[CheckResult]:
    """Run all implemented and applicable checks for ctx, enforcing P5 on errors."""
    results: list[CheckResult] = []
    category = ctx.interaction.category

    for policy in catalogue.policies:
        if category not in policy.applies_to:
            results.append(
                _synthetic_result(
                    policy,
                    status=CheckStatus.NOT_APPLICABLE,
                    reason=f"Policy does not apply to category {category!r}",
                )
            )
            continue

        if policy.status == PolicyStatus.PLANNED:
            results.append(
                _synthetic_result(
                    policy,
                    status=CheckStatus.NOT_IMPLEMENTED,
                    reason="Policy status is planned in catalogue",
                )
            )
            continue

        check = _REGISTRY.get(policy.id)
        if check is None:
            results.append(
                _synthetic_result(
                    policy,
                    status=CheckStatus.NOT_IMPLEMENTED,
                    reason=f"No detector registered for {policy.id}",
                )
            )
            continue

        t0 = time.perf_counter()
        try:
            res = check.run(ctx, policy)
            results.append(res)
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            logger.warning("Detector for %s raised %s: %s", policy.id, type(exc).__name__, exc)
            results.append(
                _synthetic_result(
                    policy,
                    status=CheckStatus.NOT_EVALUATED,
                    reason=f"detector_error: {exc}",
                    detector=getattr(check, "detector", f"check.{policy.id}"),
                    latency_ms=round(elapsed_ms, 3),
                )
            )

    return results
