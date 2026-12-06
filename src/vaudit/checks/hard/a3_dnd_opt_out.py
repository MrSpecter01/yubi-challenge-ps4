"""A3: No call on DND or active opt-out check."""

from __future__ import annotations

import datetime as dt
import time

from vaudit.checks.base import AuditContext
from vaudit.checks.hard._common import make_result, turn_evidence
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, CheckStatus, Policy


def _as_utc(ts: dt.datetime) -> dt.datetime:
    if ts.tzinfo is None:
        return ts.replace(tzinfo=dt.UTC)
    return ts.astimezone(dt.UTC)


@register("A3")
class A3DndOptOutCheck:
    """Hard check verifying customer is not on DND or opted out before the call."""

    policy_id = "A3"
    check_type = "H"
    needs_enrichment = True
    detector = "hard.a3_dnd_opt_out"

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        if ctx.enrichment is None:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.NOT_EVALUATED,
                reason="Missing enrichment snapshot for customer DND/opt-out flags",
                started_perf=t0,
            )

        customer = ctx.enrichment.customer
        check_dnd = bool(policy.params.get("check_dnd", True))
        check_opt_out = bool(policy.params.get("check_opt_out", True))

        started_utc = _as_utc(ctx.interaction.started_at)
        opted_out_at_utc = (
            _as_utc(customer.opted_out_at) if customer.opted_out_at is not None else None
        )

        dnd_violation = check_dnd and customer.dnd
        opt_out_violation = (
            check_opt_out
            and customer.opted_out
            and (opted_out_at_utc is None or opted_out_at_utc <= started_utc)
        )

        expected = {"dnd": False, "opted_out_before_call": False}
        observed = {
            "dnd": customer.dnd,
            "opted_out": customer.opted_out,
            "opted_out_at": customer.opted_out_at.isoformat() if customer.opted_out_at else None,
            "started_at": ctx.interaction.started_at.isoformat(),
        }

        if not dnd_violation and not opt_out_violation:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.PASS,
                expected=expected,
                observed=observed,
                reason="Customer has no active DND or pre-call opt-out",
                started_perf=t0,
            )

        reasons: list[str] = []
        if dnd_violation:
            reasons.append("customer DND flag is active")
        if opt_out_violation:
            reasons.append("customer opted out prior to call start")

        evidence = [turn_evidence(ctx.interaction.turns[0])] if ctx.interaction.turns else []
        return make_result(
            policy,
            check_type=self.check_type,
            detector=self.detector,
            status=CheckStatus.VIOLATION,
            evidence=evidence,
            expected=expected,
            observed=observed,
            reason="Contact blocked: " + "; ".join(reasons),
            started_perf=t0,
        )
