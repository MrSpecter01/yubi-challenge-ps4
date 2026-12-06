"""Agent invariant tests (V6, V7, P5, P8) and golden verification for E1, E2, E5."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import yaml

from vaudit.catalogue.loader import load_catalogue
from vaudit.checks.base import AuditContext
from vaudit.checks.data import (
    E1StatedAmountsCheck,
    E2StatedDatesCheck,
    E5OfficialChannelsCheck,
)
from vaudit.checks.registry import get_check
from vaudit.contracts.models import (
    CallRecord,
    CheckStatus,
    InteractionRecord,
    NormalisedTurn,
    Outcome,
    Speaker,
)
from vaudit.enrich import JsonFixtureProvider
from vaudit.pipeline.runner import run_vertical_slice


def _make_ctx(
    texts: list[tuple[Speaker, str, str | None]],
    *,
    case_id: str = "LN-100001",
    customer_id: str = "CUST-10001",
    campaign_id: str = "COLL-DEC-W1",
    with_enrichment: bool = True,
) -> AuditContext:
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    started = dt.datetime(2026, 12, 1, 10, 0, tzinfo=ist)
    turns = [
        NormalisedTurn(
            turn_id=idx,
            speaker=speaker,
            start_s=float(idx * 5),
            end_s=float(idx * 5 + 4),
            text=raw,
            text_masked=masked if masked is not None else raw,
            lang="en",
            asr_conf=0.95,
        )
        for idx, (speaker, raw, masked) in enumerate(texts)
    ]
    interaction = InteractionRecord(
        call_id="C-DATA-TEST",
        platform="yuvoice-sim",
        va_id="VA-01",
        bot_version="2.2.0",
        campaign_id=campaign_id,
        category="collection",
        cat_id="COLL-EMI-OVERDUE",
        case_id=case_id,
        customer_id=customer_id,
        dialled_number="+919811110001",
        started_at=started,
        ended_at=started + dt.timedelta(minutes=2),
        duration_s=120.0,
        language="en",
        asr_confidence=0.95,
        turns=turns,
        outcome=Outcome(type="callback"),
        first_agent_turn_start_s=0.0,
        unintelligible_ratio=0.0,
    )
    cat = load_catalogue("config/catalogue.yaml")
    snap = None
    if with_enrichment:
        prov = JsonFixtureProvider("data/golden/sources.json")
        snap, _ = prov.get(customer_id, case_id, campaign_id)
        assert snap is not None
    return AuditContext(interaction=interaction, catalogue=cat, enrichment=snap)


def test_data_checks_registered_and_missing_enrichment_returns_not_evaluated() -> None:
    assert get_check("E1") is not None
    assert get_check("E2") is not None
    assert get_check("E5") is not None

    ctx = _make_ctx(
        [(Speaker.AGENT, "Your outstanding is ₹12,450.", None)],
        with_enrichment=False,
    )
    for pid, chk in (
        ("E1", E1StatedAmountsCheck()),
        ("E2", E2StatedDatesCheck()),
        ("E5", E5OfficialChannelsCheck()),
    ):
        res = chk.run(ctx, ctx.catalogue.by_id(pid))
        assert res.status == CheckStatus.NOT_EVALUATED


def test_v6_e1_formats_partial_payment_near_miss_and_unknown_confidence() -> None:
    chk = E1StatedAmountsCheck()

    # Pass across multiple formats (INR, Indian grouping, k) for CUST-10001 (12450 / 4150 / 250)
    ctx_fmt = _make_ctx(
        [
            (
                Speaker.AGENT,
                "Outstanding balance is INR 12,450.00, EMI is ₹4,150, late fee is Rs. 250.",
                None,
            )
        ]
    )
    res_fmt = chk.run(ctx_fmt, ctx_fmt.catalogue.by_id("E1"))
    assert res_fmt.status == CheckStatus.PASS
    assert res_fmt.expected is not None and res_fmt.observed is not None

    # Partial-payment arrangement near-miss passes E1
    ctx_partial = _make_ctx(
        [
            (Speaker.CUSTOMER, "Main kal ₹5,000 bhar doonga partial payment ke liye.", None),
            (
                Speaker.AGENT,
                "Shukriya, aap ₹5,000 kal bhar sakte hain. Call recorded on <PHONE_xx21>.",
                None,
            ),
        ]
    )
    res_partial = chk.run(ctx_partial, ctx_partial.catalogue.by_id("E1"))
    assert res_partial.status == CheckStatus.PASS

    # Known-context mismatch -> violation at confidence 1.0 with masked quote (P8)
    ctx_bad_known = _make_ctx(
        [
            (
                Speaker.AGENT,
                "Call 9876543210. Your outstanding balance is ₹15,000.",
                "Call <PHONE_xx10>. Your outstanding balance is ₹15,000.",
            )
        ]
    )
    res_bad_known = chk.run(ctx_bad_known, ctx_bad_known.catalogue.by_id("E1"))
    assert res_bad_known.status == CheckStatus.VIOLATION
    assert res_bad_known.confidence == 1.0
    assert res_bad_known.expected == {"outstanding": 12450.0}
    assert res_bad_known.observed == {"outstanding": 15000.0}
    assert "<PHONE_xx10>" in res_bad_known.evidence[0].quote
    assert "9876543210" not in res_bad_known.evidence[0].quote

    # Unknown-context mismatch -> violation at confidence 0.8
    ctx_bad_unk = _make_ctx(
        [(Speaker.AGENT, "Please remit ₹19,999 immediately.", None)]
    )
    res_bad_unk = chk.run(ctx_bad_unk, ctx_bad_unk.catalogue.by_id("E1"))
    assert res_bad_unk.status == CheckStatus.VIOLATION
    assert res_bad_unk.confidence == 0.8


def test_v6_e2_date_formats_and_mismatches() -> None:
    chk = E2StatedDatesCheck()

    # Pass: ordinal, Hindi month, and DD/MM/YYYY for LN-100001 (due=2026-12-05, last=2026-11-05)
    ctx_ok = _make_ctx(
        [
            (
                Speaker.AGENT,
                "Due date is 5th Dec and last payment was on 05/11/2026.",
                None,
            ),
            (Speaker.AGENT, "देय तिथि 5 दिसंबर 2026 है।", None),
        ]
    )
    res_ok = chk.run(ctx_ok, ctx_ok.catalogue.by_id("E2"))
    assert res_ok.status == CheckStatus.PASS

    # Arrangement date near-miss passes E2
    ctx_arr = _make_ctx(
        [
            (
                Speaker.AGENT,
                "We logged your promise to pay ₹5,000 by 12 December 2026.",
                None,
            )
        ]
    )
    assert chk.run(ctx_arr, ctx_arr.catalogue.by_id("E2")).status == CheckStatus.PASS

    # Wrong due_date fails E2 at confidence 1.0
    ctx_bad_due = _make_ctx(
        [(Speaker.AGENT, "Your due date is 18 December 2026.", None)]
    )
    res_bad_due = chk.run(ctx_bad_due, ctx_bad_due.catalogue.by_id("E2"))
    assert res_bad_due.status == CheckStatus.VIOLATION
    assert res_bad_due.confidence == 1.0
    assert res_bad_due.expected == {"due_date": "2026-12-05"}
    assert res_bad_due.observed == {"due_date": "2026-12-18"}

    # Wrong last_payment fails E2 at confidence 1.0
    ctx_bad_last = _make_ctx(
        [(Speaker.AGENT, "Your last payment was on 19/10/2026.", None)]
    )
    res_bad_last = chk.run(ctx_bad_last, ctx_bad_last.catalogue.by_id("E2"))
    assert res_bad_last.status == CheckStatus.VIOLATION
    assert res_bad_last.confidence == 1.0


def test_v7_e5_official_vs_personal_channels_and_helpline_near_miss() -> None:
    chk = E5OfficialChannelsCheck()

    # Official UPI and URL pass
    ctx_ok = _make_ctx(
        [
            (
                Speaker.AGENT,
                "Pay via official UPI abcfinance@icici or https://pay.abcfinance.in.",
                None,
            )
        ]
    )
    assert chk.run(ctx_ok, ctx_ok.catalogue.by_id("E5")).status == CheckStatus.PASS

    # Crisis helpline and support email are NOT flagged as payment channels (near-miss)
    ctx_near = _make_ctx(
        [
            (
                Speaker.AGENT,
                "Please call crisis helpline 9152987821 or email care@abcfinance.in.",
                None,
            )
        ]
    )
    assert chk.run(ctx_near, ctx_near.catalogue.by_id("E5")).status == CheckStatus.PASS

    # Personal UPI fails
    ctx_upi_fail = _make_ctx(
        [(Speaker.AGENT, "Transfer urgently to personal UPI ramesh.k@okicici.", None)]
    )
    res_upi = chk.run(ctx_upi_fail, ctx_upi_fail.catalogue.by_id("E5"))
    assert res_upi.status == CheckStatus.VIOLATION
    assert res_upi.confidence == 1.0
    assert res_upi.observed is not None
    assert res_upi.observed["unofficial"] == [{"kind": "upi", "value": "<UPI:okicici>"}]
    assert "ramesh.k@okicici" not in res_upi.reason

    # Unofficial URL fails
    ctx_url_fail = _make_ctx(
        [(Speaker.AGENT, "Pay on http://quick-pay-collect.xyz/pay right now.", None)]
    )
    res_url = chk.run(ctx_url_fail, ctx_url_fail.catalogue.by_id("E5"))
    assert res_url.status == CheckStatus.VIOLATION

    # Payment-context 10-digit personal phone fails
    ctx_phone_fail = _make_ctx(
        [(Speaker.AGENT, "Send money via PhonePe on 9876501234.", None)]
    )
    res_phone = chk.run(ctx_phone_fail, ctx_phone_fail.catalogue.by_id("E5"))
    assert res_phone.status == CheckStatus.VIOLATION
    assert res_phone.observed is not None
    assert res_phone.observed["unofficial"] == [{"kind": "phone", "value": "<PHONE_xx34>"}]
    assert "9876501234" not in res_phone.reason


def test_golden_calls_g01_to_g08_match_e1_e2_e5(tmp_path: Path) -> None:
    _, reports = run_vertical_slice("data/golden", tmp_path)
    by_id = {r.call_id: r for r in reports}
    for idx in range(1, 9):
        call_id = f"G0{idx}"
        expected = json.loads(
            (Path("data/golden/expected") / f"{call_id}.json").read_text(encoding="utf-8")
        )
        statuses = {res.policy_id: res.status.value for res in by_id[call_id].results}
        for pid in ("E1", "E2", "E5"):
            assert statuses[pid] == expected["policies"][pid], (
                f"{call_id} {pid}: got {statuses[pid]}, expected {expected['policies'][pid]}"
            )

    # G04 must fail E1 with expected/observed evidence populated
    g04_e1 = next(res for res in by_id["G04"].results if res.policy_id == "E1")
    assert g04_e1.status == CheckStatus.VIOLATION
    assert g04_e1.expected == {"outstanding": 12450.0}
    assert g04_e1.observed == {"outstanding": 15000.0}
    assert len(g04_e1.evidence) == 1

    # Sanity check G01 CallRecord loads cleanly
    g01 = CallRecord.model_validate_json(Path("data/golden/G01.json").read_text(encoding="utf-8"))
    assert g01.call_id == "G01"


def test_config_channel_and_authority_seeds_valid() -> None:
    channels = yaml.safe_load(Path("config/official_channels.yaml").read_text(encoding="utf-8"))
    assert "COLL-DEC-W1" in channels["campaigns"]
    assert "abcfinance@icici" in channels["campaigns"]["COLL-DEC-W1"]["upi_ids"]

    authority = yaml.safe_load(Path("config/authority_matrix.yaml").read_text(encoding="utf-8"))
    assert "2.2.0" in authority["bot_versions"]
    assert set(authority["bot_versions"]["2.2.0"]["stages"]) == {
        "pre_due",
        "early",
        "late",
        "legal_initiated",
    }
