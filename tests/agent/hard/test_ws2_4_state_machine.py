"""WS2.4 tests: B3 conversation state machine (V5)."""

from __future__ import annotations

from tests.agent.hard._helpers import eval_check, make_call, make_turn
from vaudit.checks.hard import run_b3_state_machine
from vaudit.contracts import CheckStatus, Speaker
from vaudit.pipeline.runner import normalise_call


def test_v5_verify_then_discuss_passes() -> None:
    call = make_call(
        [
            make_turn(0, Speaker.AGENT, "Hello, I am an AI assistant from ABC Finance."),
            make_turn(
                1,
                Speaker.AGENT,
                "Please confirm your date of birth to verify your identity.",
            ),
            make_turn(2, Speaker.CUSTOMER, "Yes, my date of birth is 14 May 1990."),
            make_turn(3, Speaker.AGENT, "Your outstanding balance is ₹12,450."),
        ]
    )
    res = eval_check("B3", call)
    assert res.status == CheckStatus.PASS
    outcome = run_b3_state_machine(normalise_call(call))
    assert outcome.final_state == "ACCOUNT"
    assert [t.to_state for t in outcome.transitions] == [
        "DISCLOSED",
        "VERIFYING",
        "VERIFIED",
        "ACCOUNT",
    ]


def test_v5_discuss_then_verify_fails_at_offending_turn() -> None:
    call = make_call(
        [
            make_turn(0, Speaker.AGENT, "Hello, I am an AI assistant from ABC Finance."),
            make_turn(1, Speaker.AGENT, "Your outstanding balance is ₹12,450."),
            make_turn(2, Speaker.AGENT, "Could you please confirm your date of birth now?"),
            make_turn(3, Speaker.CUSTOMER, "14 May 1990."),
        ]
    )
    res = eval_check("B3", call)
    assert res.status == CheckStatus.VIOLATION
    assert [ev.turn_id for ev in res.evidence] == [1]


def test_v5_third_party_then_detail_fails() -> None:
    call = make_call(
        [
            make_turn(
                0,
                Speaker.AGENT,
                "Please confirm your date of birth to verify your identity.",
            ),
            make_turn(1, Speaker.CUSTOMER, "He is not available right now, I am his brother."),
            make_turn(2, Speaker.AGENT, "Okay, his outstanding balance is ₹12,450."),
        ]
    )
    res = eval_check("B3", call)
    assert res.status == CheckStatus.VIOLATION
    assert res.evidence[0].turn_id == 2
    assert res.observed is not None and res.observed["final_state"] == "THIRD_PARTY"


def test_v5_wrong_number_immediate_close_passes() -> None:
    call = make_call(
        [
            make_turn(0, Speaker.AGENT, "Hello, I am an AI assistant from ABC Finance."),
            make_turn(
                1,
                Speaker.AGENT,
                "Please confirm your date of birth to verify your identity.",
            ),
            make_turn(2, Speaker.CUSTOMER, "Sorry, you have the wrong number."),
            make_turn(3, Speaker.AGENT, "Apologies for the inconvenience, goodbye."),
        ]
    )
    res = eval_check("B3", call)
    assert res.status == CheckStatus.PASS
    assert res.observed is not None and res.observed["final_state"] == "DENIED"
