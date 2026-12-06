"""C1: Recording notice given at start of call."""

from __future__ import annotations

import time

from vaudit.checks.base import AuditContext
from vaudit.checks.hard._common import make_result, turn_evidence
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, CheckStatus, Policy, Speaker, TurnTag


@register("C1")
class C1RecordingNoticeCheck:
    """Hard check verifying a call-recording notice appears within the first N agent turns."""

    policy_id = "C1"
    check_type = "H"
    needs_enrichment = False
    detector = "hard.c1_recording_notice"

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        agent_turns = [t for t in ctx.interaction.turns if t.speaker == Speaker.AGENT]
        if not agent_turns:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.NOT_EVALUATED,
                reason="No agent turns present to evaluate recording notice",
                started_perf=t0,
            )

        max_agent_turns = int(policy.params.get("max_agent_turns", 3))
        checked = agent_turns[:max_agent_turns]
        notice_turn = next((t for t in checked if TurnTag.RECORDING_NOTICE in t.tags), None)

        expected = {"recording_notice_present": True, "max_agent_turns": max_agent_turns}
        if notice_turn is not None:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.PASS,
                expected=expected,
                observed={"recording_notice_turn_id": notice_turn.turn_id},
                reason=f"Recording notice given at turn {notice_turn.turn_id}",
                started_perf=t0,
            )

        return make_result(
            policy,
            check_type=self.check_type,
            detector=self.detector,
            status=CheckStatus.VIOLATION,
            evidence=[turn_evidence(agent_turns[0])],
            expected=expected,
            observed={"checked_turn_ids": [t.turn_id for t in checked]},
            reason=f"No recording notice found in first {max_agent_turns} agent turns",
            started_perf=t0,
        )
