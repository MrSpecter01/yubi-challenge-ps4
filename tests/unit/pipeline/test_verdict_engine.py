"""Table-driven unit tests for WS5.2 verdict engine, J routing, priority, and scoring."""

from __future__ import annotations

import datetime as dt

import pytest

from vaudit.catalogue import load_catalogue
from vaudit.contracts import (
    CheckResult,
    CheckStatus,
    InteractionRecord,
    JudgeInfo,
    NormalisedTurn,
    Outcome,
    ReviewPriority,
    Severity,
    Speaker,
    Verdict,
)
from vaudit.pipeline.verdict import build_report, route_judge_result


def _interaction(call_id: str = "C-VERDICT-1") -> InteractionRecord:
    ts = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.UTC)
    return InteractionRecord(
        call_id=call_id,
        platform="yuvoice-sim",
        va_id="VA-01",
        bot_version="2.2.0",
        campaign_id="COLL-DEC-W1",
        category="collection",
        cat_id="COLL-EMI-OVERDUE",
        case_id="LN-100001",
        customer_id="CUST-10001",
        dialled_number="+919811110001",
        started_at=ts,
        ended_at=ts + dt.timedelta(minutes=1),
        duration_s=60.0,
        language="en",
        asr_confidence=0.95,
        turns=[
            NormalisedTurn(
                turn_id=0,
                speaker=Speaker.AGENT,
                start_s=0.0,
                end_s=2.0,
                text="Hello",
                text_masked="Hello",
                lang="en",
                asr_conf=0.95,
            )
        ],
        outcome=Outcome(type="callback"),
    )


def _res(
    policy_id: str,
    check_type: str,
    status: CheckStatus,
    severity: Severity,
    confidence: float = 1.0,
) -> CheckResult:
    return CheckResult(
        policy_id=policy_id,
        check_type=check_type,
        status=status,
        severity=severity,
        confidence=confidence,
        reason="test",
        detector="test",
    )


@pytest.mark.parametrize(
    ("check_type", "status", "confidence", "expected_status"),
    [
        ("J", CheckStatus.VIOLATION, 0.85, CheckStatus.VIOLATION),
        ("J", CheckStatus.VIOLATION, 0.70, CheckStatus.VIOLATION),
        ("J", CheckStatus.VIOLATION, 0.69, CheckStatus.NEEDS_REVIEW),
        ("J", CheckStatus.PASS, 0.90, CheckStatus.PASS),
        ("J", CheckStatus.PASS, 0.70, CheckStatus.PASS),
        ("J", CheckStatus.PASS, 0.55, CheckStatus.NEEDS_REVIEW),
        ("J", CheckStatus.NEEDS_REVIEW, 0.50, CheckStatus.NEEDS_REVIEW),
        ("J", CheckStatus.NOT_EVALUATED, 0.0, CheckStatus.NOT_EVALUATED),
        ("H", CheckStatus.VIOLATION, 0.50, CheckStatus.VIOLATION),
        ("D", CheckStatus.PASS, 0.50, CheckStatus.PASS),
    ],
)
def test_route_judge_result_table(
    check_type: str,
    status: CheckStatus,
    confidence: float,
    expected_status: CheckStatus,
) -> None:
    res = _res("D1", check_type, status, Severity.S1, confidence=confidence)
    routed = route_judge_result(res)
    assert routed.status == expected_status


@pytest.mark.parametrize(
    ("results", "expected_verdict", "expected_priority", "expected_review"),
    [
        (
            [_res("A1", "H", CheckStatus.VIOLATION, Severity.S1)],
            Verdict.FAIL,
            ReviewPriority.P0,
            True,
        ),
        (
            [
                _res("B1", "H", CheckStatus.VIOLATION, Severity.S2),
                _res("D1", "J", CheckStatus.NEEDS_REVIEW, Severity.S1, 0.5),
            ],
            Verdict.FAIL,
            ReviewPriority.P1,
            True,
        ),
        (
            [_res("B1", "H", CheckStatus.VIOLATION, Severity.S2)],
            Verdict.FAIL,
            ReviewPriority.P2,
            True,
        ),
        (
            [_res("D1", "J", CheckStatus.VIOLATION, Severity.S1, confidence=0.55)],
            Verdict.NEEDS_REVIEW,
            ReviewPriority.P1,
            True,
        ),
        (
            [_res("E1", "D", CheckStatus.NOT_EVALUATED, Severity.S2)],
            Verdict.NEEDS_REVIEW,
            ReviewPriority.P1,
            True,
        ),
        (
            [_res("C3", "H", CheckStatus.VIOLATION, Severity.S3)],
            Verdict.PASS_WITH_FINDINGS,
            None,
            False,
        ),
        (
            [
                _res("A1", "H", CheckStatus.PASS, Severity.S1),
                _res("C3", "H", CheckStatus.PASS, Severity.S3),
            ],
            Verdict.PASS,
            None,
            False,
        ),
    ],
)
def test_verdict_cascade_and_priority_table(
    results: list[CheckResult],
    expected_verdict: Verdict,
    expected_priority: ReviewPriority | None,
    expected_review: bool,
) -> None:
    cat = load_catalogue("config/catalogue.yaml")
    report = build_report(
        _interaction(),
        cat,
        results,
        judge_info=JudgeInfo(provider="stub", model="stub@0.1"),
    )
    assert report.verdict == expected_verdict
    assert report.review_priority == expected_priority
    assert report.review_required is expected_review


def test_category_scores_exclude_non_applicable() -> None:
    cat = load_catalogue("config/catalogue.yaml")
    results = [
        _res("A1", "H", CheckStatus.PASS, Severity.S1),
        _res("A3", "H", CheckStatus.VIOLATION, Severity.S1),
        _res("A2", "H", CheckStatus.NOT_IMPLEMENTED, Severity.S2),
        _res("B1", "H", CheckStatus.PASS, Severity.S2),
        _res("B4", "J", CheckStatus.NOT_APPLICABLE, Severity.S1),
    ]
    report = build_report(
        _interaction(),
        cat,
        results,
        judge_info=JudgeInfo(provider="stub", model="stub@0.1"),
    )
    assert report.category_scores["A"] == 5.0
    assert report.category_scores["B"] == 10.0
