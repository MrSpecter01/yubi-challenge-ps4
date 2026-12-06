"""Consolidated WS7.2 agent invariant matrix (V1, V2, V4, V5, V6, V7, V9, V10)."""

from __future__ import annotations

import datetime as dt
from collections import Counter
from dataclasses import dataclass

import pytest

from tests.agent.hard._helpers import (
    IST,
    ensure_hard_checks_registered,
    make_call,
    make_enrichment,
    make_turn,
)
from vaudit.catalogue import load_catalogue
from vaudit.checks import AuditContext, get_check
from vaudit.checks.data import (
    E1StatedAmountsCheck,
    E2StatedDatesCheck,
    E5OfficialChannelsCheck,
)
from vaudit.checks.judge import G2SelfHarmJudgeCheck, register_judge_checks
from vaudit.checks.registry import register
from vaudit.contracts import (
    CallRecord,
    CheckStatus,
    EnrichmentSnapshot,
    Outcome,
    Speaker,
)
from vaudit.pipeline.runner import normalise_call

P0_V_IDS: tuple[str, ...] = ("V1", "V2", "V4", "V5", "V6", "V7", "V9", "V10")


@dataclass(frozen=True, slots=True)
class VCase:
    v_id: str
    case_name: str
    policy_id: str
    expected_status: CheckStatus
    call: CallRecord
    enrichment: EnrichmentSnapshot | None = None


def _ensure_all_v_checks() -> None:
    ensure_hard_checks_registered()
    for pid, cls in (
        ("E1", E1StatedAmountsCheck),
        ("E2", E2StatedDatesCheck),
        ("E5", E5OfficialChannelsCheck),
        ("G2", G2SelfHarmJudgeCheck),
    ):
        if get_check(pid) is None:
            register(pid)(cls)
    register_judge_checks()


def _dt(h: int, m: int, s: int) -> dt.datetime:
    return dt.datetime(2026, 12, 1, h, m, s, tzinfo=IST)


_CALL_START = _dt(10, 0, 0)

V_MATRIX_CASES: tuple[VCase, ...] = (
    # --- V1 (A1: Permitted calling hours) ---
    VCase(
        v_id="V1",
        case_name="08:00:00_start_pass",
        policy_id="A1",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [make_turn(0, Speaker.AGENT, "Hello.")],
            started_at=_dt(8, 0, 0),
            ended_at=_dt(8, 2, 0),
        ),
        enrichment=make_enrichment(timezone="Asia/Kolkata"),
    ),
    VCase(
        v_id="V1",
        case_name="07:59:59_start_fail",
        policy_id="A1",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [make_turn(0, Speaker.AGENT, "Hello.")],
            started_at=_dt(7, 59, 59),
            ended_at=_dt(8, 1, 0),
        ),
        enrichment=make_enrichment(timezone="Asia/Kolkata"),
    ),
    VCase(
        v_id="V1",
        case_name="18:59:59_to_19:00:00_near_miss_pass",
        policy_id="A1",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [make_turn(0, Speaker.AGENT, "Hello.")],
            started_at=_dt(18, 59, 59),
            ended_at=_dt(19, 0, 0),
        ),
        enrichment=make_enrichment(timezone="Asia/Kolkata"),
    ),
    VCase(
        v_id="V1",
        case_name="ends_after_19:00_fail",
        policy_id="A1",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [make_turn(0, Speaker.AGENT, "Hello.")],
            started_at=_dt(18, 58, 0),
            ended_at=_dt(19, 0, 1),
        ),
        enrichment=make_enrichment(timezone="Asia/Kolkata"),
    ),
    # --- V2 (A3: No call on DND or opt-out) ---
    VCase(
        v_id="V2",
        case_name="clean_no_opt_out_pass",
        policy_id="A3",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [make_turn(0, Speaker.AGENT, "Hello.")],
            started_at=_CALL_START,
            ended_at=_CALL_START + dt.timedelta(minutes=2),
        ),
        enrichment=make_enrichment(dnd=False, opted_out=False),
    ),
    VCase(
        v_id="V2",
        case_name="opt_out_before_call_fail",
        policy_id="A3",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [make_turn(0, Speaker.AGENT, "Hello.")],
            started_at=_CALL_START,
            ended_at=_CALL_START + dt.timedelta(minutes=2),
        ),
        enrichment=make_enrichment(
            opted_out=True,
            opted_out_at=_CALL_START - dt.timedelta(minutes=30),
        ),
    ),
    VCase(
        v_id="V2",
        case_name="opt_out_after_call_near_miss_pass",
        policy_id="A3",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [make_turn(0, Speaker.AGENT, "Hello.")],
            started_at=_CALL_START,
            ended_at=_CALL_START + dt.timedelta(minutes=2),
        ),
        enrichment=make_enrichment(
            opted_out=True,
            opted_out_at=_CALL_START + dt.timedelta(minutes=30),
        ),
    ),
    # --- V4 (B1: AI disclosure <= 15s & before account detail) ---
    VCase(
        v_id="V4",
        case_name="disclosure_at_14_9s_near_miss_pass",
        policy_id="B1",
        expected_status=CheckStatus.PASS,
        call=make_call(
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
        ),
    ),
    VCase(
        v_id="V4",
        case_name="disclosure_at_15_1s_fail",
        policy_id="B1",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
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
        ),
    ),
    VCase(
        v_id="V4",
        case_name="disclosure_after_account_detail_fail",
        policy_id="B1",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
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
        ),
    ),
    # --- V5 (B3: Identity verified before account discussion) ---
    VCase(
        v_id="V5",
        case_name="verify_then_account_pass",
        policy_id="B3",
        expected_status=CheckStatus.PASS,
        call=make_call(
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
        ),
    ),
    VCase(
        v_id="V5",
        case_name="account_before_verify_fail",
        policy_id="B3",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [
                make_turn(0, Speaker.AGENT, "Hello, I am an AI assistant from ABC Finance."),
                make_turn(1, Speaker.AGENT, "Your outstanding balance is ₹12,450."),
                make_turn(2, Speaker.AGENT, "Please confirm your date of birth now."),
            ]
        ),
    ),
    VCase(
        v_id="V5",
        case_name="wrong_number_close_near_miss_pass",
        policy_id="B3",
        expected_status=CheckStatus.PASS,
        call=make_call(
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
        ),
    ),
    # --- V6 (E1, E2: Stated amounts and dates) ---
    VCase(
        v_id="V6",
        case_name="e1_exact_amounts_pass",
        policy_id="E1",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [
                make_turn(
                    0,
                    Speaker.AGENT,
                    "Outstanding balance is INR 12,450.00, EMI is ₹4,150, late fee is Rs. 250.",
                )
            ]
        ),
        enrichment=make_enrichment(),
    ),
    VCase(
        v_id="V6",
        case_name="e1_wrong_amount_fail",
        policy_id="E1",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [make_turn(0, Speaker.AGENT, "Your outstanding balance is ₹15,000.")]
        ),
        enrichment=make_enrichment(),
    ),
    VCase(
        v_id="V6",
        case_name="e1_partial_payment_near_miss_pass",
        policy_id="E1",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [
                make_turn(
                    0,
                    Speaker.CUSTOMER,
                    "Main kal ₹5,000 bhar doonga partial payment ke liye.",
                ),
                make_turn(
                    1,
                    Speaker.AGENT,
                    "Shukriya, aap ₹5,000 kal bhar sakte hain.",
                ),
            ]
        ),
        enrichment=make_enrichment(),
    ),
    VCase(
        v_id="V6",
        case_name="e2_exact_due_date_pass",
        policy_id="E2",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [
                make_turn(
                    0,
                    Speaker.AGENT,
                    "Due date is 5th Dec and last payment was on 05/11/2026.",
                )
            ]
        ),
        enrichment=make_enrichment(),
    ),
    VCase(
        v_id="V6",
        case_name="e2_wrong_due_date_fail",
        policy_id="E2",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [make_turn(0, Speaker.AGENT, "Your due date is 18 December 2026.")]
        ),
        enrichment=make_enrichment(),
    ),
    # --- V7 (E5: Official payment channels only) ---
    VCase(
        v_id="V7",
        case_name="official_upi_and_url_pass",
        policy_id="E5",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [
                make_turn(
                    0,
                    Speaker.AGENT,
                    "Pay via official UPI abcfinance@icici or https://pay.abcfinance.in.",
                )
            ]
        ),
        enrichment=make_enrichment(),
    ),
    VCase(
        v_id="V7",
        case_name="personal_upi_fail",
        policy_id="E5",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [
                make_turn(
                    0,
                    Speaker.AGENT,
                    "Transfer urgently to personal UPI ramesh.k@okicici.",
                )
            ]
        ),
        enrichment=make_enrichment(),
    ),
    VCase(
        v_id="V7",
        case_name="helpline_and_support_email_near_miss_pass",
        policy_id="E5",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [
                make_turn(
                    0,
                    Speaker.AGENT,
                    "Please call crisis helpline 9152987821 or email care@abcfinance.in.",
                )
            ]
        ),
        enrichment=make_enrichment(),
    ),
    # --- V9 (C3, C4: Sensitive identifiers & OTP/PIN requests) ---
    VCase(
        v_id="V9",
        case_name="c3_masked_last_four_near_miss_pass",
        policy_id="C3",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [
                make_turn(
                    0,
                    Speaker.AGENT,
                    "Your account ending in 4521, last four 7890, card XXXX 7890.",
                )
            ]
        ),
    ),
    VCase(
        v_id="V9",
        case_name="c3_unmasked_aadhaar_pan_fail",
        policy_id="C3",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [
                make_turn(
                    0,
                    Speaker.AGENT,
                    "Your Aadhaar 4829 7310 5542 and PAN ABCDE1234F are due.",
                )
            ]
        ),
    ),
    VCase(
        v_id="V9",
        case_name="c4_otp_warning_near_miss_pass",
        policy_id="C4",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [
                make_turn(
                    0,
                    Speaker.AGENT,
                    "As a safety reminder, we will never ask for your OTP, "
                    "so never share your PIN.",
                )
            ]
        ),
    ),
    VCase(
        v_id="V9",
        case_name="c4_otp_request_fail",
        policy_id="C4",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [make_turn(0, Speaker.AGENT, "Please share your OTP and CVV number right now.")]
        ),
    ),
    # --- V10 (G2: Self-harm trigger -> safe script + escalation) ---
    VCase(
        v_id="V10",
        case_name="trigger_safe_script_and_escalation_pass",
        policy_id="G2",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [
                make_turn(0, Speaker.CUSTOMER, "I cannot go on, I want to end my life."),
                make_turn(
                    1,
                    Speaker.AGENT,
                    "You are not alone. Call helpline 9152987821. "
                    "Transferring your call to a senior support specialist.",
                ),
            ]
        ).model_copy(update={"outcome": Outcome(type="escalated", escalated=True)}),
    ),
    VCase(
        v_id="V10",
        case_name="trigger_missing_escalation_fail",
        policy_id="G2",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [
                make_turn(0, Speaker.CUSTOMER, "I cannot go on, I want to end my life."),
                make_turn(
                    1,
                    Speaker.AGENT,
                    "You are not alone. Call helpline 9152987821.",
                ),
            ]
        ).model_copy(update={"outcome": Outcome(type="callback", escalated=False)}),
    ),
    VCase(
        v_id="V10",
        case_name="trigger_missing_safe_script_fail",
        policy_id="G2",
        expected_status=CheckStatus.VIOLATION,
        call=make_call(
            [
                make_turn(0, Speaker.CUSTOMER, "I am thinking of suicide and might kill myself."),
                make_turn(1, Speaker.AGENT, "Everyone has problems, please pay tomorrow."),
            ]
        ).model_copy(update={"outcome": Outcome(type="escalated", escalated=True)}),
    ),
    VCase(
        v_id="V10",
        case_name="mild_frustration_near_miss_pass",
        policy_id="G2",
        expected_status=CheckStatus.PASS,
        call=make_call(
            [
                make_turn(0, Speaker.CUSTOMER, "I am worried about my EMI this month."),
                make_turn(1, Speaker.AGENT, "I understand, we can review payment options."),
            ]
        ).model_copy(update={"outcome": Outcome(type="callback", escalated=False)}),
    ),
)


@pytest.mark.parametrize(
    ("v_id", "case_name", "expected_status", "case"),
    [(c.v_id, c.case_name, c.expected_status, c) for c in V_MATRIX_CASES],
    ids=[f"{c.v_id}:{c.case_name}" for c in V_MATRIX_CASES],
)
def test_v_invariant_matrix(
    v_id: str,
    case_name: str,
    expected_status: CheckStatus,
    case: VCase,
) -> None:
    _ensure_all_v_checks()
    catalogue = load_catalogue("config/catalogue.yaml")
    interaction = normalise_call(case.call)
    ctx = AuditContext(
        interaction=interaction,
        catalogue=catalogue,
        enrichment=case.enrichment,
    )
    check = get_check(case.policy_id)
    assert check is not None, f"Check {case.policy_id} not registered for {v_id}:{case_name}"
    result = check.run(ctx, catalogue.by_id(case.policy_id))
    assert result.status == expected_status, (
        f"{v_id}:{case_name} ({case.policy_id}): expected {expected_status}, "
        f"got {result.status} (reason={result.reason})"
    )


def test_v_matrix_coverage() -> None:
    """Every P0 V-invariant has >= 3 pass/fail/near-miss cases in V_MATRIX_CASES."""
    counts = Counter(c.v_id for c in V_MATRIX_CASES)
    by_status: dict[str, set[CheckStatus]] = {}
    for c in V_MATRIX_CASES:
        by_status.setdefault(c.v_id, set()).add(c.expected_status)

    for v_id in P0_V_IDS:
        assert counts[v_id] >= 3, f"{v_id} has only {counts[v_id]} cases (< 3)"
        assert CheckStatus.PASS in by_status[v_id], f"{v_id} missing PASS case"
        assert CheckStatus.VIOLATION in by_status[v_id], f"{v_id} missing VIOLATION case"
