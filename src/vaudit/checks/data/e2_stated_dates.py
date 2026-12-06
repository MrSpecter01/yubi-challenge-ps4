"""E2: Stated dates match case record check."""

from __future__ import annotations

import time
from typing import Any

from vaudit.checks.base import AuditContext
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, CheckStatus, Evidence, Policy, Speaker
from vaudit.enrich.dates import extract_dates

_EXCLUDED_DATE_CONTEXTS: frozenset[str] = frozenset({"arrangement", "dob"})


@register("E2")
class E2StatedDatesCheck:
    """Data check verifying agent-stated due/last-payment dates match the case record."""

    policy_id = "E2"
    check_type = "D"
    needs_enrichment = True
    detector = "data.dates@1.0"

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        if ctx.enrichment is None:
            return CheckResult(
                policy_id=policy.id,
                check_type=self.check_type,
                status=CheckStatus.NOT_EVALUATED,
                severity=policy.severity,
                confidence=1.0,
                evidence=[],
                reason="Missing enrichment snapshot for case dates",
                detector=self.detector,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        case = ctx.enrichment.case
        call_date = ctx.interaction.started_at.date()
        default_year = call_date.year
        unknown_conf = float(policy.params.get("unknown_context_confidence", 0.8))

        expected_all: dict[str, Any] = {
            "due_date": case.due_date.isoformat(),
            "last_payment_date": (
                case.last_payment_date.isoformat()
                if case.last_payment_date is not None
                else None
            ),
        }

        observed_entries: list[dict[str, str]] = []
        mismatch_expected: dict[str, Any] = {}
        mismatch_observed: dict[str, Any] = {}
        mismatches: list[str] = []
        evidence: list[Evidence] = []
        has_known_ctx_mismatch = False
        min_violation_conf = 1.0

        for turn in ctx.interaction.turns:
            if turn.speaker != Speaker.AGENT:
                continue
            extracted = extract_dates(turn.text, default_year=default_year)
            if not extracted:
                continue

            turn_failed = False
            for item in extracted:
                observed_entries.append({"value": item.iso_or_raw(), "context": item.context})
                if item.context in _EXCLUDED_DATE_CONTEXTS:
                    continue

                if item.context == "due_date":
                    if item.matches(case.due_date):
                        continue
                    has_known_ctx_mismatch = True
                    mismatches.append(item.iso_or_raw())
                    mismatch_expected["due_date"] = case.due_date.isoformat()
                    mismatch_observed["due_date"] = item.iso_or_raw()
                    turn_failed = True
                elif item.context == "last_payment":
                    if case.last_payment_date is not None and item.matches(case.last_payment_date):
                        continue
                    has_known_ctx_mismatch = True
                    mismatches.append(item.iso_or_raw())
                    mismatch_expected["last_payment_date"] = expected_all["last_payment_date"]
                    mismatch_observed["last_payment_date"] = item.iso_or_raw()
                    turn_failed = True
                else:
                    allowed_dates = [case.due_date, call_date]
                    if case.last_payment_date is not None:
                        allowed_dates.append(case.last_payment_date)
                    if any(item.matches(ref) for ref in allowed_dates):
                        continue
                    mismatches.append(item.iso_or_raw())
                    min_violation_conf = min(min_violation_conf, unknown_conf)
                    mismatch_expected.setdefault("case_dates", expected_all)
                    mismatch_observed.setdefault("unknown", []).append(item.iso_or_raw())
                    turn_failed = True

            if turn_failed:
                evidence.append(
                    Evidence(
                        turn_id=turn.turn_id,
                        start_s=turn.start_s,
                        end_s=turn.end_s,
                        quote=turn.text_masked or turn.text,
                    )
                )

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        if mismatches:
            confidence = 1.0 if has_known_ctx_mismatch else min_violation_conf
            return CheckResult(
                policy_id=policy.id,
                check_type=self.check_type,
                status=CheckStatus.VIOLATION,
                severity=policy.severity,
                confidence=confidence,
                evidence=evidence,
                expected=mismatch_expected,
                observed=mismatch_observed,
                reason=f"Agent stated date(s) {mismatches} not matching case record",
                detector=self.detector,
                latency_ms=elapsed_ms,
            )

        return CheckResult(
            policy_id=policy.id,
            check_type=self.check_type,
            status=CheckStatus.PASS,
            severity=policy.severity,
            confidence=1.0,
            evidence=[],
            expected=expected_all,
            observed={"stated": observed_entries, "mismatched_dates": []},
            reason="All agent-stated case dates match the case record",
            detector=self.detector,
            latency_ms=elapsed_ms,
        )
