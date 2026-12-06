"""Unit tests for Check interface and registry dispatch."""

from __future__ import annotations

import datetime as dt

from vaudit.catalogue import load_catalogue
from vaudit.checks import (
    AuditContext,
    clear_registry,
    register,
    run_applicable,
)
from vaudit.contracts import (
    CheckResult,
    CheckStatus,
    InteractionRecord,
    NormalisedTurn,
    Outcome,
    Policy,
    Speaker,
)


def _sample_interaction(category: str = "collection") -> InteractionRecord:
    return InteractionRecord(
        call_id="C-TEST-1",
        platform="yuvoice-sim",
        va_id="VA-01",
        bot_version="2.2.0",
        campaign_id="COLL-DEC-W1",
        category=category,
        cat_id="COLL-EMI-OVERDUE",
        case_id="LN-1",
        customer_id="CUST-1",
        dialled_number="+919811110001",
        started_at=dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.UTC),
        ended_at=dt.datetime(2026, 12, 1, 10, 2, tzinfo=dt.UTC),
        duration_s=120.0,
        language="en",
        asr_confidence=0.95,
        turns=[
            NormalisedTurn(
                turn_id=0,
                speaker=Speaker.AGENT,
                start_s=0.0,
                end_s=5.0,
                text="Hello",
                text_masked="Hello",
                lang="en",
                asr_conf=0.95,
            )
        ],
        outcome=Outcome(type="callback"),
        first_agent_turn_start_s=0.0,
        unintelligible_ratio=0.0,
    )


def test_registry_statuses_pass_error_planned_and_not_applicable() -> None:
    clear_registry()
    cat = load_catalogue("config/catalogue.yaml")

    @register("A1")
    class DummyPassCheck:
        policy_id = "A1"
        check_type = "H"
        needs_enrichment = False

        def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
            return CheckResult(
                policy_id=policy.id,
                check_type="H",
                status=CheckStatus.PASS,
                severity=policy.severity,
                confidence=1.0,
                evidence=[],
                reason="Within calling hours",
                detector="test.dummy",
            )

    @register("A3")
    class RaisingCheck:
        policy_id = "A3"
        check_type = "H"
        needs_enrichment = False

        def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
            raise RuntimeError("boom")

    ctx = AuditContext(interaction=_sample_interaction("sales"), catalogue=cat)
    results = {r.policy_id: r for r in run_applicable(ctx, cat)}

    assert results["A1"].status == CheckStatus.PASS
    assert results["A3"].status == CheckStatus.NOT_EVALUATED
    assert "detector_error: boom" in results["A3"].reason
    assert results["A4"].status == CheckStatus.NOT_IMPLEMENTED  # planned in catalogue
    assert results["B3"].status == CheckStatus.NOT_APPLICABLE  # not applicable to sales

    clear_registry()
