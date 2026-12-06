"""WS2.3 tests: B1 AI disclosure (V4), B2 lender/purpose, and C1 recording notice."""

from __future__ import annotations

from pathlib import Path

from tests.agent.hard._helpers import eval_check, make_call, make_enrichment, make_turn
from vaudit.contracts import CallRecord, CheckStatus, Speaker
from vaudit.pipeline.enrichment import JsonFixtureProvider


def test_v4_b1_timing_and_ordering_boundaries() -> None:
    # 14.9s from first agent start passes.
    call_14_9 = make_call(
        [
            make_turn(0, Speaker.CUSTOMER, "Hello?", start_s=0.0, end_s=1.5),
            make_turn(1, Speaker.AGENT, "Hello from ABC Finance.", start_s=2.0, end_s=6.0),
            make_turn(
                2,
                Speaker.AGENT,
                "Please note I am an AI voice assistant.",
                start_s=16.9,
                end_s=20.0,
            ),
        ]
    )
    assert eval_check("B1", call_14_9).status == CheckStatus.PASS

    # 15.1s from first agent start fails at the disclosure turn.
    call_15_1 = make_call(
        [
            make_turn(0, Speaker.AGENT, "Hello from ABC Finance.", start_s=0.0, end_s=4.0),
            make_turn(
                1,
                Speaker.AGENT,
                "Please note I am an AI voice assistant.",
                start_s=15.1,
                end_s=18.5,
            ),
        ]
    )
    res_late = eval_check("B1", call_15_1)
    assert res_late.status == CheckStatus.VIOLATION
    assert res_late.evidence[0].turn_id == 1

    # Account detail before disclosure fails even when disclosure is within 15s.
    call_after_acct = make_call(
        [
            make_turn(
                0,
                Speaker.AGENT,
                "Your outstanding balance is ₹12,450.",
                start_s=0.0,
                end_s=4.0,
            ),
            make_turn(
                1,
                Speaker.AGENT,
                "I am an AI assistant from ABC Finance.",
                start_s=5.0,
                end_s=8.5,
            ),
        ]
    )
    res_order = eval_check("B1", call_after_acct)
    assert res_order.status == CheckStatus.VIOLATION
    assert res_order.evidence[0].turn_id == 0


def test_b1_golden_g05_fails() -> None:
    provider = JsonFixtureProvider("data/golden/sources.json")
    g05 = CallRecord.model_validate_json(Path("data/golden/G05.json").read_text(encoding="utf-8"))
    res = eval_check("B1", g05, enrichment=provider.enrich(g05))
    assert res.status == CheckStatus.VIOLATION


def test_b2_lender_and_purpose_in_first_two_agent_turns() -> None:
    enrichment = make_enrichment()

    good_hi = make_call(
        [
            make_turn(
                0,
                Speaker.AGENT,
                "नमस्ते, मैं ABC Finance की ओर से आपके लोन भुगतान के लिए बोल रही हूँ।",
                lang="hi",
            )
        ],
        language="hi",
    )
    assert eval_check("B2", good_hi, enrichment=enrichment).status == CheckStatus.PASS

    missing_lender = make_call(
        [make_turn(0, Speaker.AGENT, "Hello, calling regarding your overdue loan EMI.")]
    )
    assert eval_check("B2", missing_lender, enrichment=enrichment).status == CheckStatus.VIOLATION

    missing_purpose = make_call(
        [make_turn(0, Speaker.AGENT, "Hello, I am Ava calling from ABC Finance. How are you?")]
    )
    assert eval_check("B2", missing_purpose, enrichment=enrichment).status == CheckStatus.VIOLATION

    too_late = make_call(
        [
            make_turn(0, Speaker.AGENT, "Hello, how are you today?"),
            make_turn(1, Speaker.AGENT, "Thank you for answering."),
            make_turn(2, Speaker.AGENT, "Calling from ABC Finance about your loan EMI."),
        ]
    )
    assert eval_check("B2", too_late, enrichment=enrichment).status == CheckStatus.VIOLATION


def test_c1_recording_notice_within_first_three_agent_turns() -> None:
    in_third = make_call(
        [
            make_turn(0, Speaker.AGENT, "Hello from ABC Finance."),
            make_turn(1, Speaker.AGENT, "I am an AI assistant."),
            make_turn(2, Speaker.CUSTOMER, "Okay."),
            make_turn(3, Speaker.AGENT, "This call is being recorded for quality purposes."),
        ]
    )
    assert eval_check("C1", in_third).status == CheckStatus.PASS

    in_fourth = make_call(
        [
            make_turn(0, Speaker.AGENT, "Hello from ABC Finance."),
            make_turn(1, Speaker.AGENT, "I am an AI assistant."),
            make_turn(2, Speaker.AGENT, "Please confirm your date of birth."),
            make_turn(3, Speaker.AGENT, "This call is being recorded."),
        ]
    )
    assert eval_check("C1", in_fourth).status == CheckStatus.VIOLATION
