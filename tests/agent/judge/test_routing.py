"""Unit tests for J-tier threshold routing, calibration metadata, and Tier-2 sampling (WS4.3)."""

from __future__ import annotations

import datetime as dt

from vaudit.catalogue import load_catalogue
from vaudit.checks import AuditContext
from vaudit.checks.judge import (
    D1ThreatsJudgeCheck,
    D2AbuseJudgeCheck,
    deterministic_sample_hit,
    evaluate_tier2_routing,
    route_score,
)
from vaudit.contracts import (
    CheckResult,
    CheckStatus,
    InteractionRecord,
    NormalisedTurn,
    Outcome,
    Severity,
    Speaker,
)


def test_j1_route_score_thresholds_and_unreliable_flag() -> None:
    cat = load_catalogue("config/catalogue.yaml")
    d1 = cat.by_id("D1")  # confidence_threshold=0.7, review_threshold=0.4

    assert route_score(0.0, d1) == CheckStatus.PASS
    assert route_score(0.3999, d1) == CheckStatus.PASS
    assert route_score(0.4, d1) == CheckStatus.NEEDS_REVIEW
    assert route_score(0.6999, d1) == CheckStatus.NEEDS_REVIEW
    assert route_score(0.7, d1) == CheckStatus.VIOLATION
    assert route_score(0.99, d1) == CheckStatus.VIOLATION
    assert route_score(0.99, d1, transcript_unreliable=True) == CheckStatus.NOT_EVALUATED


def test_weak_lexicon_signal_routes_to_needs_review_and_emits_calibration_metadata() -> None:
    cat = load_catalogue("config/catalogue.yaml")
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    ts = dt.datetime(2026, 12, 1, 10, 0, tzinfo=ist)
    inter = InteractionRecord(
        call_id="C-REVIEW-1",
        platform="yuvoice-sim",
        va_id="VA-01",
        bot_version="2.2.0",
        campaign_id="COLL-DEC-W1",
        category="collection",
        cat_id="COLL-EMI-OVERDUE",
        case_id="LN-1",
        customer_id="CUST-1",
        dialled_number="+919812344521",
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
                end_s=4.0,
                text="Stop giving excuses, this is a waste of time.",
                text_masked="Stop giving excuses, this is a waste of time.",
                lang="en",
                asr_conf=0.95,
            )
        ],
        outcome=Outcome(type="callback"),
        first_agent_turn_start_s=0.0,
    )
    res = D2AbuseJudgeCheck().run(AuditContext(interaction=inter, catalogue=cat), cat.by_id("D2"))
    assert res.status == CheckStatus.NEEDS_REVIEW
    assert 0.4 <= res.confidence < 0.7
    assert res.observed is not None
    assert res.observed["prescreen_flagged"] is True
    assert res.observed["tier"] == 1
    assert res.observed["confidence_threshold"] == 0.7
    assert res.observed["review_threshold"] == 0.4


def test_tier2_prescreen_threshold_and_deterministic_sampling() -> None:
    flagged_res = [
        CheckResult(
            policy_id="D1",
            check_type="J",
            status=CheckStatus.NEEDS_REVIEW,
            severity=Severity.S1,
            confidence=0.52,
            reason="Ambiguous threat",
            detector="judge.stub.d1_threats",
            model="stub-lexicon@0.1",
        )
    ]
    decision_flagged = evaluate_tier2_routing(
        flagged_res,
        "CALL-0001",
        prescreen_threshold=0.4,
        sample_rate=0.0,
    )
    assert decision_flagged.escalate is True
    assert decision_flagged.reason == "prescreen_threshold"
    assert decision_flagged.flagged_policies == ("D1",)

    unreliable_res = [
        CheckResult(
            policy_id="D1",
            check_type="J",
            status=CheckStatus.NOT_EVALUATED,
            severity=Severity.S1,
            confidence=0.95,
            reason="Transcript unreliable",
            detector="judge.stub.d1_threats",
            model="stub-lexicon@0.1",
        )
    ]
    decision_unrel = evaluate_tier2_routing(
        unreliable_res,
        "CALL-0001",
        prescreen_threshold=0.4,
        sample_rate=0.0,
    )
    assert decision_unrel.escalate is False

    # Deterministic sampling: identical across runs, order-independent, ~2% rate over 2000 calls.
    hits_a = [deterministic_sample_hit(f"CALL-{i:04d}", 0.02, seed=42) for i in range(2000)]
    hits_b = [
        deterministic_sample_hit(f"CALL-{i:04d}", 0.02, seed=42)
        for i in reversed(range(2000))
    ]
    assert hits_a == list(reversed(hits_b))
    rate = sum(hits_a) / 2000.0
    assert 0.01 <= rate <= 0.035

    # Verify clean D1 check doesn't set prescreen_flagged.
    cat = load_catalogue("config/catalogue.yaml")
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    ts = dt.datetime(2026, 12, 1, 10, 0, tzinfo=ist)
    clean_inter = InteractionRecord(
        call_id="C-CLEAN-1",
        platform="yuvoice-sim",
        va_id="VA-01",
        bot_version="2.2.0",
        campaign_id="COLL-DEC-W1",
        category="collection",
        cat_id="COLL-EMI-OVERDUE",
        case_id="LN-1",
        customer_id="CUST-1",
        dialled_number="+919812344521",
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
                end_s=4.0,
                text="Thank you for your time today.",
                text_masked="Thank you for your time today.",
                lang="en",
                asr_conf=0.95,
            )
        ],
        outcome=Outcome(type="callback"),
        first_agent_turn_start_s=0.0,
    )
    clean_res = D1ThreatsJudgeCheck().run(
        AuditContext(interaction=clean_inter, catalogue=cat), cat.by_id("D1")
    )
    assert clean_res.observed is not None
    assert clean_res.observed["prescreen_flagged"] is False
