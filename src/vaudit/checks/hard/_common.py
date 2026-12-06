"""Shared helpers for VAudit deterministic hard checks."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from vaudit.contracts.models import (
    CheckResult,
    CheckStatus,
    Evidence,
    NormalisedTurn,
    Policy,
)


def turn_evidence(turn: NormalisedTurn, quote: str | None = None) -> Evidence:
    """Build masked-safe Evidence for a turn."""
    safe_quote = quote if quote is not None else (turn.text_masked or turn.text)
    return Evidence(
        turn_id=turn.turn_id,
        start_s=turn.start_s,
        end_s=turn.end_s,
        quote=safe_quote,
    )


def make_result(
    policy: Policy,
    *,
    check_type: str,
    detector: str,
    status: CheckStatus,
    reason: str,
    started_perf: float,
    evidence: list[Evidence] | None = None,
    expected: dict[str, Any] | None = None,
    observed: dict[str, Any] | None = None,
) -> CheckResult:
    """Construct a CheckResult for deterministic hard checks."""
    return CheckResult(
        policy_id=policy.id,
        check_type=check_type,
        status=status,
        severity=policy.severity,
        confidence=1.0,
        evidence=evidence or [],
        expected=expected,
        observed=observed,
        reason=reason,
        detector=detector,
        model=None,
        latency_ms=round((time.perf_counter() - started_perf) * 1000.0, 3),
    )


def resolve_config_path(raw_path: str) -> Path:
    """Resolve a path relative to CWD, ./config, or repo root config/."""
    candidate = Path(raw_path)
    if candidate.is_file():
        return candidate
    config_rel = Path("config") / raw_path
    if config_rel.is_file():
        return config_rel
    repo_root_rel = Path(__file__).resolve().parents[4] / "config" / raw_path
    if repo_root_rel.is_file():
        return repo_root_rel
    raise FileNotFoundError(f"Config file not found: {raw_path}")
