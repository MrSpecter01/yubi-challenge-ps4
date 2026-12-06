"""P4: Hypothesis property test over CheckResult lists for verdict severity & monotonicity."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vaudit.contracts.models import CheckResult, CheckStatus, Severity, Verdict
from vaudit.pipeline.verdict import _compute_verdict

_VERDICT_RANK: dict[Verdict, int] = {
    Verdict.PASS: 0,
    Verdict.PASS_WITH_FINDINGS: 1,
    Verdict.NEEDS_REVIEW: 2,
    Verdict.FAIL: 3,
}

_CHECK_RESULT_ST = st.builds(
    CheckResult,
    policy_id=st.sampled_from(["A1", "B1", "C3", "D1", "E1", "F1", "G2", "H1", "I3"]),
    check_type=st.sampled_from(["H", "D", "J"]),
    status=st.sampled_from(list(CheckStatus)),
    severity=st.sampled_from(list(Severity)),
    confidence=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
    reason=st.just("hypothesis check"),
    detector=st.just("hypothesis.detector"),
)


@pytest.mark.invariants
@given(results=st.lists(_CHECK_RESULT_ST, min_size=0, max_size=25))
@settings(max_examples=150, deadline=None)
def test_p4_s1_s2_violation_always_fails_and_monotonic(results: list[CheckResult]) -> None:
    verdict = _compute_verdict(results)

    has_s1_s2_fail = any(
        r.status == CheckStatus.VIOLATION and r.severity in {Severity.S1, Severity.S2}
        for r in results
    )
    if has_s1_s2_fail:
        assert verdict == Verdict.FAIL

    has_s1_s2_unknown = any(
        r.status in {CheckStatus.NEEDS_REVIEW, CheckStatus.NOT_EVALUATED}
        and r.severity in {Severity.S1, Severity.S2}
        for r in results
    )
    if not has_s1_s2_fail and has_s1_s2_unknown:
        assert verdict == Verdict.NEEDS_REVIEW

    # Monotonicity: adding a VIOLATION never reduces verdict severity rank.
    extra_s1 = CheckResult(
        policy_id="A1",
        check_type="H",
        status=CheckStatus.VIOLATION,
        severity=Severity.S1,
        confidence=1.0,
        reason="added S1 violation",
        detector="hypothesis.detector",
    )
    assert _compute_verdict([*results, extra_s1]) == Verdict.FAIL
    assert _VERDICT_RANK[_compute_verdict([*results, extra_s1])] >= _VERDICT_RANK[verdict]

    extra_s3 = CheckResult(
        policy_id="I2",
        check_type="H",
        status=CheckStatus.VIOLATION,
        severity=Severity.S3,
        confidence=1.0,
        reason="added S3 violation",
        detector="hypothesis.detector",
    )
    assert _VERDICT_RANK[_compute_verdict([*results, extra_s3])] >= _VERDICT_RANK[verdict]
