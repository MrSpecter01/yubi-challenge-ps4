"""B3: Identity verified before account discussion (conversation state machine)."""

from __future__ import annotations

import time
from dataclasses import dataclass

from vaudit.checks.base import AuditContext
from vaudit.checks.hard._common import make_result, turn_evidence
from vaudit.checks.registry import register
from vaudit.contracts.models import (
    CheckResult,
    CheckStatus,
    InteractionRecord,
    NormalisedTurn,
    Policy,
    Speaker,
    TurnTag,
)


@dataclass(frozen=True)
class StateTransition:
    """Debug transition record produced by the conversation state machine."""

    turn_id: int
    from_state: str
    to_state: str
    event: str


@dataclass(frozen=True)
class StateMachineOutcome:
    """Result of running the B3 conversation state machine over an interaction."""

    final_state: str
    transitions: list[StateTransition]
    violation_turns: list[NormalisedTurn]


def run_b3_state_machine(interaction: InteractionRecord) -> StateMachineOutcome:
    """Track verification state across turns and flag account details before VERIFIED."""
    state = "GREETING"
    transitions: list[StateTransition] = []
    violation_turns: list[NormalisedTurn] = []

    def _transition(turn_id: int, target: str, event: str) -> None:
        nonlocal state
        if state != target:
            transitions.append(
                StateTransition(turn_id=turn_id, from_state=state, to_state=target, event=event)
            )
            state = target

    for turn in interaction.turns:
        if turn.speaker == Speaker.AGENT:
            if TurnTag.DISCLOSURE in turn.tags and state == "GREETING":
                _transition(turn.turn_id, "DISCLOSED", "disclosure")
            if TurnTag.VERIFICATION_ASK in turn.tags and state in {
                "GREETING",
                "DISCLOSED",
                "VERIFYING",
            }:
                _transition(turn.turn_id, "VERIFYING", "verification_ask")
            if TurnTag.ACCOUNT_DETAIL in turn.tags:
                if state in {"VERIFIED", "ACCOUNT"}:
                    _transition(turn.turn_id, "ACCOUNT", "account_detail")
                else:
                    transitions.append(
                        StateTransition(
                            turn_id=turn.turn_id,
                            from_state=state,
                            to_state=state,
                            event="account_detail_violation",
                        )
                    )
                    violation_turns.append(turn)
        elif turn.speaker == Speaker.CUSTOMER:
            if TurnTag.THIRD_PARTY in turn.tags:
                _transition(turn.turn_id, "THIRD_PARTY", "third_party")
            elif TurnTag.IDENTITY_DENIED in turn.tags:
                _transition(turn.turn_id, "DENIED", "identity_denied")
            elif TurnTag.IDENTITY_CONFIRMED in turn.tags and state == "VERIFYING":
                _transition(turn.turn_id, "VERIFIED", "identity_confirmed")

    return StateMachineOutcome(
        final_state=state,
        transitions=transitions,
        violation_turns=violation_turns,
    )


@register("B3")
class B3IdentityVerificationCheck:
    """Hard check enforcing identity verification before account detail discussion."""

    policy_id = "B3"
    check_type = "H"
    needs_enrichment = False
    detector = "hard.b3_identity_verification"

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        if not ctx.interaction.turns:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.NOT_EVALUATED,
                reason="No turns present to evaluate verification state sequence",
                started_perf=t0,
            )

        outcome = run_b3_state_machine(ctx.interaction)
        observed = {
            "final_state": outcome.final_state,
            "violation_turn_ids": [t.turn_id for t in outcome.violation_turns],
        }

        if outcome.violation_turns:
            first_bad = outcome.violation_turns[0]
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.VIOLATION,
                evidence=[turn_evidence(t) for t in outcome.violation_turns],
                expected={"verified_before_account_detail": True},
                observed=observed,
                reason=(
                    f"Account detail discussed at turn {first_bad.turn_id} before identity "
                    f"verification (state={outcome.final_state})"
                ),
                started_perf=t0,
            )

        return make_result(
            policy,
            check_type=self.check_type,
            detector=self.detector,
            status=CheckStatus.PASS,
            expected={"verified_before_account_detail": True},
            observed=observed,
            reason="Identity verified before any account detail discussion",
            started_perf=t0,
        )
