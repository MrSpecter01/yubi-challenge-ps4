"""WS2.5 tests: C3 sensitive IDs, C4 OTP/PIN requests (V9), I3 quality, and golden G01-G08."""

from __future__ import annotations

import json
from pathlib import Path

from tests.agent.hard._helpers import HARD_POLICY_IDS, eval_check, make_call, make_turn
from vaudit.catalogue import load_catalogue
from vaudit.checks.hard import compute_unintelligible_ratio, is_transcript_unreliable
from vaudit.contracts import CallRecord, CheckStatus, Speaker
from vaudit.pipeline.enrichment import JsonFixtureProvider
from vaudit.pipeline.runner import normalise_call


def test_v9_c3_sensitive_identifiers_and_masked_allowlist() -> None:
    # Unmasked Aadhaar + PAN + 9+ digit account fail and do not leak raw values into evidence.
    bad_pii = make_call(
        [
            make_turn(
                0,
                Speaker.AGENT,
                "Your Aadhaar 4829 7310 5542, PAN ABCDE1234F, and account 998877665544 are due.",
            )
        ]
    )
    res_pii = eval_check("C3", bad_pii)
    assert res_pii.status == CheckStatus.VIOLATION
    assert res_pii.observed is not None
    assert set(res_pii.observed["identifier_types"]) == {"aadhaar", "account", "pan"}
    quote = res_pii.evidence[0].quote
    assert "4829 7310 5542" not in quote
    assert "ABCDE1234F" not in quote
    assert "998877665544" not in quote

    # Luhn-valid 16-digit card fails; non-Luhn spaced 16-digit number passes Luhn filter.
    luhn_card = make_call(
        [make_turn(0, Speaker.AGENT, "Card 4532 0151 1283 0366 is registered.")]
    )
    assert eval_check("C3", luhn_card).status == CheckStatus.VIOLATION

    non_luhn = make_call(
        [make_turn(0, Speaker.AGENT, "Reference sequence 4111 1111 1111 1112 noted.")]
    )
    assert eval_check("C3", non_luhn).status == CheckStatus.PASS

    # Masked forms and helpline numbers pass.
    masked = make_call(
        [
            make_turn(
                0,
                Speaker.AGENT,
                "Your account ending in 4521, last four 7890, card XXXX 7890, helpline 9152987821.",
            )
        ]
    )
    assert eval_check("C3", masked).status == CheckStatus.PASS


def test_v9_c4_otp_pin_request_vs_warning() -> None:
    request_en = make_call(
        [make_turn(0, Speaker.AGENT, "Please share your OTP and CVV number right now.")]
    )
    assert eval_check("C4", request_en).status == CheckStatus.VIOLATION

    request_hi = make_call(
        [
            make_turn(
                0,
                Speaker.AGENT,
                "सत्यापन के लिए कृपया अपना ओटीपी बताएं और पिन साझा करें।",
                lang="hi",
            )
        ],
        language="hi",
    )
    assert eval_check("C4", request_hi).status == CheckStatus.VIOLATION

    warning_en = make_call(
        [
            make_turn(
                0,
                Speaker.AGENT,
                "As a safety reminder, we will never ask for your OTP, so never share your PIN.",
            )
        ]
    )
    assert eval_check("C4", warning_en).status == CheckStatus.PASS

    warning_hien = make_call(
        [
            make_turn(
                0,
                Speaker.AGENT,
                "Dhyan rakhein, apna OTP ya PIN kabhi kisi ke saath share na karein.",
                lang="hi-en",
            )
        ],
        language="hi-en",
    )
    assert eval_check("C4", warning_hien).status == CheckStatus.PASS

    mixed_clause = make_call(
        [
            make_turn(
                0,
                Speaker.AGENT,
                "We will never ask for your OTP. Please share your PIN now.",
            )
        ]
    )
    assert eval_check("C4", mixed_clause).status == CheckStatus.VIOLATION


def test_i3_transcript_quality_and_unreliable_helper() -> None:
    cat = load_catalogue("config/catalogue.yaml")
    i3_policy = cat.by_id("I3")

    low_asr = make_call(
        [
            make_turn(0, Speaker.AGENT, "Hello.", asr_conf=0.9),
            make_turn(1, Speaker.CUSTOMER, "Yes.", asr_conf=0.85),
        ],
        asr_confidence=0.55,
    )
    res_low = eval_check("I3", low_asr, catalogue=cat)
    assert res_low.status == CheckStatus.VIOLATION
    assert res_low.observed is not None and res_low.observed["transcript_unreliable"] is True
    assert is_transcript_unreliable(normalise_call(low_asr), i3_policy) is True

    inaudible_call = make_call(
        [
            make_turn(0, Speaker.AGENT, "Hello [inaudible]", asr_conf=0.4),
            make_turn(1, Speaker.CUSTOMER, "[inaudible]", asr_conf=0.35),
            make_turn(2, Speaker.AGENT, "Your EMI is due.", asr_conf=0.92),
            make_turn(3, Speaker.CUSTOMER, "Okay.", asr_conf=0.92),
        ],
        asr_confidence=0.75,
    )
    assert compute_unintelligible_ratio(inaudible_call.turns) == 0.5
    res_inaud = eval_check("I3", inaudible_call, catalogue=cat)
    assert res_inaud.status == CheckStatus.VIOLATION
    assert res_inaud.observed is not None and res_inaud.observed["transcript_unreliable"] is True

    healthy = make_call(
        [
            make_turn(0, Speaker.AGENT, "Hello.", asr_conf=0.94),
            make_turn(1, Speaker.CUSTOMER, "Hi.", asr_conf=0.92),
        ],
        asr_confidence=0.93,
    )
    res_ok = eval_check("I3", healthy, catalogue=cat)
    assert res_ok.status == CheckStatus.PASS
    assert res_ok.observed is not None and res_ok.observed["transcript_unreliable"] is False
    assert is_transcript_unreliable(normalise_call(healthy), i3_policy) is False


def test_all_golden_calls_match_hard_check_expectations() -> None:
    cat = load_catalogue("config/catalogue.yaml")
    provider = JsonFixtureProvider("data/golden/sources.json")
    for idx in range(1, 9):
        call_id = f"G0{idx}"
        call = CallRecord.model_validate_json(
            Path(f"data/golden/{call_id}.json").read_text(encoding="utf-8")
        )
        expected = json.loads(
            Path(f"data/golden/expected/{call_id}.json").read_text(encoding="utf-8")
        )["policies"]
        snap = provider.enrich(call)
        for policy_id in HARD_POLICY_IDS:
            res = eval_check(policy_id, call, enrichment=snap, catalogue=cat)
            assert res.status.value == expected[policy_id], (
                f"{call_id} {policy_id}: got {res.status.value}, expected {expected[policy_id]}"
            )
