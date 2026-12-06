"""E1: Stated amounts match case record check."""

from __future__ import annotations

import time
from typing import Any

from vaudit.checks.base import AuditContext
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, CheckStatus, Evidence, Policy, Speaker
from vaudit.enrich.amounts import extract_amounts

_CONTEXT_TO_CASE_FIELD: dict[str, str] = {
    "outstanding": "outstanding",
    "emi": "emi_amount",
    "overdue": "overdue_amount",
    "late_fee": "late_fee",
}


def _close(a: float, b: float, tolerance: float) -> bool:
    return abs(a - b) <= tolerance


@register("E1")
class E1StatedAmountsCheck:
    """Data check verifying agent-stated amounts match the enriched case record."""

    policy_id = "E1"
    check_type = "D"
    needs_enrichment = True
    detector = "data.amounts@1.0"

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
                reason="Missing enrichment snapshot for case amounts",
                detector=self.detector,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        case = ctx.enrichment.case
        tolerance = float(policy.params.get("tolerance", 0.0))
        unknown_conf = float(policy.params.get("unknown_context_confidence", 0.8))

        case_amounts = {
            "outstanding": case.outstanding,
            "emi_amount": case.emi_amount,
            "overdue_amount": case.overdue_amount,
            "late_fee": case.late_fee,
        }
        all_case_values = list(case_amounts.values())

        customer_stated: list[float] = []
        observed_entries: list[dict[str, Any]] = []
        mismatch_expected: dict[str, Any] = {}
        mismatch_observed: dict[str, Any] = {}
        mismatches: list[float] = []
        evidence: list[Evidence] = []
        min_violation_conf = 1.0
        has_known_ctx_mismatch = False

        for turn in ctx.interaction.turns:
            extracted = extract_amounts(turn.text)
            if turn.speaker == Speaker.CUSTOMER:
                customer_stated.extend(item.value for item in extracted)
                continue
            if turn.speaker != Speaker.AGENT or not extracted:
                continue

            turn_failed = False
            for item in extracted:
                observed_entries.append({"value": item.value, "context": item.context})
                if item.context == "arrangement":
                    continue

                case_field = _CONTEXT_TO_CASE_FIELD.get(item.context)
                if case_field is not None:
                    expected_val = case_amounts[case_field]
                    if _close(item.value, expected_val, tolerance):
                        continue
                    has_known_ctx_mismatch = True
                    mismatches.append(item.value)
                    mismatch_expected[case_field] = expected_val
                    mismatch_observed[case_field] = item.value
                    turn_failed = True
                else:
                    # Unknown or principal context: passes if it matches any case amount.
                    if any(_close(item.value, ref, tolerance) for ref in all_case_values):
                        continue
                    if item.context == "unknown" and any(
                        _close(item.value, c_val, tolerance) for c_val in customer_stated
                    ):
                        continue
                    mismatches.append(item.value)
                    min_violation_conf = min(min_violation_conf, unknown_conf)
                    mismatch_expected.setdefault("case_amounts", case_amounts)
                    mismatch_observed.setdefault(item.context, []).append(item.value)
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
                reason=f"Agent stated amount(s) {mismatches} not matching case record",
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
            expected={**case_amounts, "tolerance": tolerance},
            observed={"stated": observed_entries, "mismatched_amounts": []},
            reason="All agent-stated case amounts match the case record",
            detector=self.detector,
            latency_ms=elapsed_ms,
        )
