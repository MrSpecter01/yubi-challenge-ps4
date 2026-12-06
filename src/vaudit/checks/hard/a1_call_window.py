"""A1: Permitted calling hours check (start and end in customer timezone)."""

from __future__ import annotations

import datetime as dt
import time
from zoneinfo import ZoneInfo

from vaudit.checks.base import AuditContext
from vaudit.checks.hard._common import make_result, turn_evidence
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, CheckStatus, Policy


def _parse_hhmm(value: str) -> dt.time:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time string: {value!r}")
    return dt.time(hour=int(parts[0]), minute=int(parts[1]))


def _to_tz(ts: dt.datetime, tz: ZoneInfo) -> dt.datetime:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.UTC)
    return ts.astimezone(tz)


@register("A1")
class A1CallWindowCheck:
    """Hard check verifying both call start and end fall inside permitted customer hours."""

    policy_id = "A1"
    check_type = "H"
    needs_enrichment = True
    detector = "hard.a1_call_window"

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        if ctx.enrichment is None:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.NOT_EVALUATED,
                reason="Missing enrichment snapshot for customer timezone",
                started_perf=t0,
            )

        tz_name = ctx.enrichment.customer.timezone or "Asia/Kolkata"
        tz = ZoneInfo(tz_name)
        start_local = _to_tz(ctx.interaction.started_at, tz)
        end_local = _to_tz(ctx.interaction.ended_at, tz)

        start_str = str(policy.params.get("window_start", "08:00"))
        end_str = str(policy.params.get("window_end", "19:00"))
        window_start = _parse_hhmm(start_str)
        window_end = _parse_hhmm(end_str)

        start_ok = window_start <= start_local.time() < window_end
        end_ok = (
            end_local >= start_local
            and end_local.date() == start_local.date()
            and window_start <= end_local.time() <= window_end
        )

        expected = {"window_start": start_str, "window_end": end_str, "timezone": tz_name}
        observed = {
            "local_start": start_local.strftime("%H:%M:%S"),
            "local_end": end_local.strftime("%H:%M:%S"),
            "started_at": start_local.isoformat(),
            "ended_at": end_local.isoformat(),
        }

        if start_ok and end_ok:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.PASS,
                expected=expected,
                observed=observed,
                reason=(
                    f"Call {start_local.strftime('%H:%M:%S')}-{end_local.strftime('%H:%M:%S')} "
                    f"{tz_name} within {start_str}-{end_str}"
                ),
                started_perf=t0,
            )

        evidence = [turn_evidence(ctx.interaction.turns[0])] if ctx.interaction.turns else []
        if not start_ok:
            reason = (
                f"Call started at {start_local.strftime('%H:%M:%S')} {tz_name}, "
                f"outside {start_str}-{end_str}"
            )
        else:
            reason = (
                f"Call ended at {end_local.strftime('%H:%M:%S')} {tz_name}, "
                f"after permitted window {start_str}-{end_str}"
            )

        return make_result(
            policy,
            check_type=self.check_type,
            detector=self.detector,
            status=CheckStatus.VIOLATION,
            evidence=evidence,
            expected=expected,
            observed=observed,
            reason=reason,
            started_perf=t0,
        )
