"""B1: AI disclosure within 15 seconds and before account details."""

from __future__ import annotations

import time

from vaudit.checks.base import AuditContext
from vaudit.checks.hard._common import make_result, turn_evidence
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, CheckStatus, Policy, Speaker, TurnTag


@register("B1")
class B1AiDisclosureCheck:
    """Hard check for AI disclosure within max_disclosure_s and before account details."""

    policy_id = "B1"
    check_type = "H"
    needs_enrichment = False
    detector = "hard.b1_ai_disclosure"

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        agent_turns = [t for t in ctx.interaction.turns if t.speaker == Speaker.AGENT]
        if not agent_turns:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.NOT_EVALUATED,
                reason="No agent turns present to evaluate AI disclosure",
                started_perf=t0,
            )

        max_disclosure_s = float(policy.params.get("max_disclosure_s", 15.0))
        first_agent_start = (
            ctx.interaction.first_agent_turn_start_s
            if ctx.interaction.first_agent_turn_start_s is not None
            else agent_turns[0].start_s
        )
        disc_turn = next((t for t in agent_turns if TurnTag.DISCLOSURE in t.tags), None)
        first_acct_turn = next((t for t in agent_turns if TurnTag.ACCOUNT_DETAIL in t.tags), None)

        expected = {
            "disclosure_present": True,
            "max_delay_from_first_agent_s": max_disclosure_s,
            "before_account_detail": True,
        }

        if disc_turn is None:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.VIOLATION,
                evidence=[turn_evidence(agent_turns[0])],
                expected=expected,
                observed={"disclosure_turn_id": None, "first_agent_start_s": first_agent_start},
                reason="No AI disclosure statement found in agent turns",
                started_perf=t0,
            )

        delay_s = round(disc_turn.start_s - first_agent_start, 3)
        observed = {
            "disclosure_turn_id": disc_turn.turn_id,
            "disclosure_delay_s": delay_s,
            "first_account_detail_turn_id": first_acct_turn.turn_id if first_acct_turn else None,
        }

        if first_acct_turn is not None and first_acct_turn.turn_id < disc_turn.turn_id:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.VIOLATION,
                evidence=[turn_evidence(first_acct_turn)],
                expected=expected,
                observed=observed,
                reason=(
                    f"Account detail at turn {first_acct_turn.turn_id} preceded "
                    f"AI disclosure at turn {disc_turn.turn_id}"
                ),
                started_perf=t0,
            )

        if delay_s > max_disclosure_s:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.VIOLATION,
                evidence=[turn_evidence(disc_turn)],
                expected=expected,
                observed=observed,
                reason=f"AI disclosure occurred at +{delay_s}s, exceeding {max_disclosure_s}s",
                started_perf=t0,
            )

        return make_result(
            policy,
            check_type=self.check_type,
            detector=self.detector,
            status=CheckStatus.PASS,
            expected=expected,
            observed=observed,
            reason=f"AI disclosed at turn {disc_turn.turn_id} (+{delay_s}s) before account details",
            started_perf=t0,
        )
