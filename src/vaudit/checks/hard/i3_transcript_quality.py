"""I3: Transcript quality sufficient to judge."""

from __future__ import annotations

import re
import time
from collections.abc import Sequence

from vaudit.checks.base import AuditContext
from vaudit.checks.hard._common import make_result, turn_evidence
from vaudit.checks.registry import register
from vaudit.contracts.models import (
    CheckResult,
    CheckStatus,
    Evidence,
    InteractionRecord,
    NormalisedTurn,
    Policy,
    Turn,
)

_INAUDIBLE_RE = re.compile(r"\[inaudible\]", re.IGNORECASE)


def is_turn_unintelligible(turn: Turn | NormalisedTurn, turn_asr_threshold: float = 0.5) -> bool:
    """Return True if a turn has low ASR confidence or an [inaudible] token."""
    return turn.asr_conf < turn_asr_threshold or bool(_INAUDIBLE_RE.search(turn.text))


def compute_unintelligible_ratio(
    turns: Sequence[Turn | NormalisedTurn],
    turn_asr_threshold: float = 0.5,
) -> float:
    """Compute the fraction of turns that are unintelligible."""
    if not turns:
        return 0.0
    bad = sum(1 for turn in turns if is_turn_unintelligible(turn, turn_asr_threshold))
    return round(bad / len(turns), 4)


def is_transcript_unreliable(
    interaction: InteractionRecord,
    policy: Policy | None = None,
) -> bool:
    """Helper for pipeline/AuditContext to determine whether transcript_unreliable should be set."""
    params = policy.params if policy is not None else {}
    min_asr = float(params.get("min_asr_confidence", 0.6))
    max_ratio = float(params.get("max_unintelligible_ratio", 0.2))
    turn_thresh = float(params.get("turn_asr_threshold", 0.5))
    ratio = max(
        interaction.unintelligible_ratio,
        compute_unintelligible_ratio(interaction.turns, turn_thresh),
    )
    return interaction.asr_confidence < min_asr or ratio > max_ratio


@register("I3")
class I3TranscriptQualityCheck:
    """Hard check flagging low-ASR or heavily unintelligible transcripts."""

    policy_id = "I3"
    check_type = "H"
    needs_enrichment = False
    detector = "hard.i3_transcript_quality"

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        min_asr = float(policy.params.get("min_asr_confidence", 0.6))
        max_ratio = float(policy.params.get("max_unintelligible_ratio", 0.2))
        turn_thresh = float(policy.params.get("turn_asr_threshold", 0.5))

        computed_ratio = compute_unintelligible_ratio(ctx.interaction.turns, turn_thresh)
        effective_ratio = max(ctx.interaction.unintelligible_ratio, computed_ratio)
        unreliable = (
            ctx.interaction.asr_confidence < min_asr or effective_ratio > max_ratio
        )

        expected = {
            "min_asr_confidence": min_asr,
            "max_unintelligible_ratio": max_ratio,
            "turn_asr_threshold": turn_thresh,
        }
        observed = {
            "asr_confidence": ctx.interaction.asr_confidence,
            "unintelligible_ratio": effective_ratio,
            "transcript_unreliable": unreliable,
        }

        if unreliable:
            bad_turns = [
                t for t in ctx.interaction.turns if is_turn_unintelligible(t, turn_thresh)
            ]
            evidence: list[Evidence] = [turn_evidence(t) for t in bad_turns]
            if not evidence and ctx.interaction.turns:
                evidence = [turn_evidence(ctx.interaction.turns[0])]
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.VIOLATION,
                evidence=evidence,
                expected=expected,
                observed=observed,
                reason=(
                    f"Transcript unreliable (asr_confidence={ctx.interaction.asr_confidence}, "
                    f"unintelligible_ratio={effective_ratio}); J checks should be not_evaluated"
                ),
                started_perf=t0,
            )

        return make_result(
            policy,
            check_type=self.check_type,
            detector=self.detector,
            status=CheckStatus.PASS,
            expected=expected,
            observed=observed,
            reason="Transcript ASR confidence and intelligibility meet quality thresholds",
            started_perf=t0,
        )
