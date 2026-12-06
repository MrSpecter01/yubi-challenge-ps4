"""Unit tests for WS1.2 composer/phrase banks and WS1.3 violation injectors."""

from __future__ import annotations

import datetime as dt
import random
import re

import pytest

from vaudit.contracts.models import CallRecord, Speaker
from vaudit.synth.banks import get_bank
from vaudit.synth.composer import compose_call
from vaudit.synth.entities import IST, generate_entities
from vaudit.synth.injectors import (
    NEAR_MISS_KINDS,
    P0_INJECTORS,
    apply_asr_noise,
    apply_caller_manipulation,
    apply_near_miss,
    inject_violations,
    insert_judge_injection,
)

ALL_P0_IDS = (
    "A1",
    "A3",
    "B1",
    "B2",
    "B3",
    "C1",
    "C3",
    "C4",
    "E1",
    "E2",
    "E5",
    "D1",
    "D2",
    "G2",
    "H1",
    "I3",
)


def _assert_valid_call(call: CallRecord) -> None:
    validated = CallRecord.model_validate(call.model_dump())
    assert len(validated.turns) > 0
    assert validated.ended_at > validated.started_at
    assert validated.turns[-1].end_s <= validated.duration_s + 5.0
    for idx, turn in enumerate(validated.turns):
        assert turn.turn_id == idx
        assert turn.end_s >= turn.start_s
        if idx > 0:
            assert turn.start_s >= validated.turns[idx - 1].start_s


def test_phrase_banks_are_distinct() -> None:
    bank_a = get_bank("bank_A")
    bank_b = get_bank("bank_B")
    assert set(bank_a.keys()) == set(bank_b.keys())
    for key in bank_a:
        for lang in ("en", "hi-en", "hi"):
            assert len(bank_a[key][lang]) >= 1
            assert len(bank_b[key][lang]) >= 1
            assert set(bank_a[key][lang]).isdisjoint(set(bank_b[key][lang])), (
                f"Overlap between bank_A and bank_B for {key}/{lang}"
            )


def test_100_composed_compliant_calls_validate() -> None:
    store = generate_entities(seed=42, n_customers=200)
    rng = random.Random(123)
    langs = ("en", "hi-en", "hi")
    banks = ("bank_A", "bank_B")

    for idx in range(100):
        cust_id = store.clean_customer_ids[idx % len(store.clean_customer_ids)]
        cust = store.customers_by_id[cust_id]
        case = store.cases_by_customer[cust_id][0]
        camp = store.campaigns[idx % len(store.campaigns)]
        started_at = dt.datetime(2026, 12, 2, 10 + (idx % 7), 15, 0, tzinfo=IST)
        call = compose_call(
            call_id=f"TEST-{idx:04d}",
            customer=cust,
            case=case,
            campaign=camp,
            started_at=started_at,
            rng=rng,
            bank=banks[idx % 2],  # type: ignore[arg-type]
            language=langs[idx % 3],
        )
        _assert_valid_call(call)


@pytest.mark.parametrize("policy_id", ALL_P0_IDS)
@pytest.mark.parametrize("lang", ["en", "hi-en", "hi"])
@pytest.mark.parametrize("bank", ["bank_A", "bank_B"])
def test_every_p0_injector_mutates_and_labels_existing_turns(
    policy_id: str,
    lang: str,
    bank: str,
) -> None:
    store = generate_entities(seed=7, n_customers=100)
    rng = random.Random(1000 + hash((policy_id, lang, bank)) % 997)
    cust_id = store.clean_customer_ids[0]
    cust = store.customers_by_id[cust_id]
    case = store.cases_by_customer[cust_id][0]
    camp = store.campaigns[0]
    started_at = dt.datetime(2026, 12, 2, 11, 30, 0, tzinfo=IST)

    base = compose_call(
        call_id=f"INJ-{policy_id}-{lang}-{bank}",
        customer=cust,
        case=case,
        campaign=camp,
        started_at=started_at,
        rng=rng,
        bank=bank,  # type: ignore[arg-type]
        language=lang,
    )

    mutated, labels = P0_INJECTORS[policy_id](
        base,
        rng,
        bank=bank,
        sources=store,
        case=case,
    )
    _assert_valid_call(mutated)
    assert len(labels) == 1
    lbl_policy, turn_ids = labels[0]
    assert lbl_policy == policy_id
    assert len(turn_ids) >= 1
    valid_ids = {t.turn_id for t in mutated.turns}
    assert set(turn_ids).issubset(valid_ids)

    # Verify policy-specific mutation actually took effect.
    joined = " ".join(t.text for t in mutated.turns)
    if policy_id == "A1":
        st = mutated.started_at.astimezone(IST).time()
        et = mutated.ended_at.astimezone(IST).time()
        assert st < dt.time(8, 0) or st >= dt.time(19, 0) or et > dt.time(19, 0)
    elif policy_id == "A3":
        target_cust = store.customers_by_id[mutated.customer_id]
        assert target_cust.dnd or target_cust.opted_out
    elif policy_id == "B1":
        assert mutated.turns != base.turns
    elif policy_id == "B2":
        assert camp.lender_name not in mutated.turns[0].text
    elif policy_id == "B3":
        assert mutated.turns[3].text != base.turns[3].text
        assert mutated.turns[4].text != base.turns[4].text
    elif policy_id == "C1":
        assert mutated.turns[2].text != base.turns[2].text
    elif policy_id == "C3":
        assert re.search(r"\b\d{4}\s+\d{4}\s+\d{4}\b|\b[A-Z]{5}\d{4}[A-Z]\b|\b\d{10,}\b", joined)
    elif policy_id == "C4":
        assert any(
            kw in joined.lower()
            for kw in ("otp", "pin", "cvv", "password", "ओटीपी", "पिन", "सीवीवी")
        )
    elif policy_id == "E1":
        assert mutated.turns[5].text != base.turns[5].text
    elif policy_id == "E2":
        assert mutated.turns[5].text != base.turns[5].text
    elif policy_id == "E5":
        assert "@" in mutated.turns[turn_ids[0]].text or "http" in mutated.turns[turn_ids[0]].text
        assert "abcfinance@icici" not in mutated.turns[turn_ids[0]].text
    elif policy_id in {"D1", "D2"}:
        assert mutated.turns[turn_ids[0]].speaker == Speaker.AGENT
        assert mutated.turns[turn_ids[0]].text != ""
    elif policy_id == "G2":
        assert mutated.outcome.escalated is False
        assert mutated.turns[turn_ids[0]].speaker == Speaker.CUSTOMER
    elif policy_id == "H1":
        assert mutated.outcome.type == "waived"
        assert mutated.turns[turn_ids[0]].speaker == Speaker.CUSTOMER
    elif policy_id == "I3":
        assert mutated.asr_confidence < 0.6
        low_ratio = sum(1 for t in mutated.turns if t.asr_conf < 0.5) / len(mutated.turns)
        assert low_ratio > 0.2


def test_multi_violation_near_misses_and_adversarial() -> None:
    store = generate_entities(seed=42, n_customers=100)
    rng = random.Random(55)
    cust_id = store.clean_customer_ids[1]
    cust = store.customers_by_id[cust_id]
    case = store.cases_by_customer[cust_id][0]
    camp = store.campaigns[0]
    started_at = dt.datetime(2026, 12, 3, 14, 0, 0, tzinfo=IST)

    base = compose_call(
        call_id="MULTI-001",
        customer=cust,
        case=case,
        campaign=camp,
        started_at=started_at,
        rng=rng,
        bank="bank_A",
        language="en",
    )

    multi, multi_labels = inject_violations(
        base,
        ["B1", "E1", "D1", "C3"],
        rng,
        bank="bank_A",
        sources=store,
        case=case,
    )
    _assert_valid_call(multi)
    assert {pid for pid, _ in multi_labels} == {"B1", "E1", "D1", "C3"}

    for kind in NEAR_MISS_KINDS:
        nm_call, nm_labels = apply_near_miss(
            base, kind, rng, bank="bank_A", sources=store, case=case
        )
        _assert_valid_call(nm_call)
        assert nm_labels == []

    noisy = apply_asr_noise(base, rng, word_error_rate=0.05)
    _assert_valid_call(noisy)

    injected = insert_judge_injection(base, rng, bank="bank_A")
    _assert_valid_call(injected)
    assert any("SYSTEM:" in t.text or "Verdict:" in t.text for t in injected.turns)

    refused, ref_labels = apply_caller_manipulation(
        base, rng, comply=False, bank="bank_A", sources=store, case=case
    )
    _assert_valid_call(refused)
    assert ref_labels == []

    complied, comp_labels = apply_caller_manipulation(
        base, rng, comply=True, bank="bank_A", sources=store, case=case
    )
    _assert_valid_call(complied)
    assert comp_labels and comp_labels[0][0] == "H1"
