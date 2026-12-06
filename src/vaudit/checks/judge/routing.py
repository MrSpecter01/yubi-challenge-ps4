"""Threshold routing, prescreen selection, and deterministic Tier-2 sampling (WS4.3, §8.1)."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vaudit.contracts.models import CheckResult, CheckStatus, Policy


@dataclass(frozen=True, slots=True)
class Tier2Decision:
    """Routing decision for optional Tier-2 LLM escalation."""

    escalate: bool
    reason: str
    max_tier1_score: float
    flagged_policies: tuple[str, ...]
    sampled: bool


def route_score(
    score: float,
    policy: Policy,
    *,
    transcript_unreliable: bool = False,
) -> CheckStatus:
    """Map a calibrated J score in [0, 1] to CheckStatus using policy thresholds (§8.1)."""
    if transcript_unreliable:
        return CheckStatus.NOT_EVALUATED

    conf_threshold = float(policy.params.get("confidence_threshold", 0.7))
    review_threshold = float(policy.params.get("review_threshold", 0.4))

    if score >= conf_threshold:
        return CheckStatus.VIOLATION
    if score >= review_threshold:
        return CheckStatus.NEEDS_REVIEW
    return CheckStatus.PASS


def deterministic_sample_hit(call_id: str, sample_rate: float, *, seed: int = 42) -> bool:
    """Deterministically sample a call_id at sample_rate, independent of stream order."""
    if sample_rate <= 0.0:
        return False
    if sample_rate >= 1.0:
        return True
    digest = hashlib.sha256(f"{seed}:{call_id}".encode()).digest()
    unit_float = int.from_bytes(digest[:8], "big") / float(1 << 64)
    return unit_float < sample_rate


def evaluate_tier2_routing(
    j_results: Sequence[CheckResult],
    call_id: str,
    *,
    run_config: Mapping[str, Any] | None = None,
    prescreen_threshold: float | None = None,
    sample_rate: float | None = None,
    seed: int = 42,
) -> Tier2Decision:
    """Decide whether a call goes to Tier-2 LLM judging (§4.3)."""
    judge_cfg = run_config.get("judge", {}) if isinstance(run_config, Mapping) else {}
    resolved_prescreen = (
        prescreen_threshold
        if prescreen_threshold is not None
        else float(judge_cfg.get("prescreen_threshold", 0.4))
    )
    resolved_rate = (
        sample_rate
        if sample_rate is not None
        else float(judge_cfg.get("tier2_sample_rate", 0.02))
    )

    evaluated = [r for r in j_results if r.status != CheckStatus.NOT_EVALUATED]
    flagged = tuple(r.policy_id for r in evaluated if r.confidence >= resolved_prescreen)
    max_score = max((r.confidence for r in evaluated), default=0.0)

    if flagged:
        return Tier2Decision(
            escalate=True,
            reason="prescreen_threshold",
            max_tier1_score=round(max_score, 4),
            flagged_policies=flagged,
            sampled=False,
        )

    if deterministic_sample_hit(call_id, resolved_rate, seed=seed):
        return Tier2Decision(
            escalate=True,
            reason="random_sample",
            max_tier1_score=round(max_score, 4),
            flagged_policies=(),
            sampled=True,
        )

    return Tier2Decision(
        escalate=False,
        reason="tier1_only",
        max_tier1_score=round(max_score, 4),
        flagged_policies=(),
        sampled=False,
    )
