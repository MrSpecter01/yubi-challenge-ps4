"""Shared helpers and fixtures for WS2 hard-check agent tests."""

from __future__ import annotations

import datetime as dt

import vaudit.checks.hard as hard_pkg
from vaudit.catalogue import Catalogue, load_catalogue
from vaudit.checks import AuditContext, get_check, register
from vaudit.contracts import (
    CallRecord,
    Campaign,
    CaseRecord,
    CheckResult,
    CustomerProfile,
    EnrichmentSnapshot,
    Outcome,
    Speaker,
    Turn,
)
from vaudit.pipeline.runner import normalise_call

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

HARD_POLICY_IDS: tuple[str, ...] = ("A1", "A3", "B1", "B2", "B3", "C1", "C3", "C4", "I3")


def ensure_hard_checks_registered() -> None:
    """Re-register hard checks if another unit test cleared the global registry."""
    check_classes = (
        hard_pkg.A1CallWindowCheck,
        hard_pkg.A3DndOptOutCheck,
        hard_pkg.B1AiDisclosureCheck,
        hard_pkg.B2LenderPurposeCheck,
        hard_pkg.B3IdentityVerificationCheck,
        hard_pkg.C1RecordingNoticeCheck,
        hard_pkg.C3SensitiveIdentifiersCheck,
        hard_pkg.C4OtpPinRequestCheck,
        hard_pkg.I3TranscriptQualityCheck,
    )
    for cls in check_classes:
        if get_check(cls.policy_id) is None:
            register(cls.policy_id)(cls)


def make_turn(
    turn_id: int,
    speaker: Speaker,
    text: str,
    *,
    start_s: float | None = None,
    end_s: float | None = None,
    lang: str = "en",
    asr_conf: float = 0.95,
) -> Turn:
    s = float(turn_id * 4) if start_s is None else start_s
    e = s + 3.5 if end_s is None else end_s
    return Turn(
        turn_id=turn_id,
        speaker=speaker,
        start_s=s,
        end_s=e,
        text=text,
        lang=lang,
        asr_conf=asr_conf,
    )


def make_call(
    turns: list[Turn],
    *,
    call_id: str = "C-HARD-TEST",
    started_at: dt.datetime | None = None,
    ended_at: dt.datetime | None = None,
    language: str = "en",
    asr_confidence: float = 0.95,
) -> CallRecord:
    start = started_at or dt.datetime(2026, 12, 1, 10, 0, 0, tzinfo=IST)
    end = ended_at or (start + dt.timedelta(seconds=90))
    return CallRecord(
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
        started_at=start,
        ended_at=end,
        duration_s=max(0.0, (end - start).total_seconds()),
        language=language,
        asr_confidence=asr_confidence,
        turns=turns,
        outcome=Outcome(type="callback"),
    )


def make_enrichment(
    *,
    timezone: str = "Asia/Kolkata",
    dnd: bool = False,
    opted_out: bool = False,
    opted_out_at: dt.datetime | None = None,
    lender_name: str = "ABC Finance",
    purpose_keywords: list[str] | None = None,
) -> EnrichmentSnapshot:
    return EnrichmentSnapshot(
        snapshot_id="SNAP-TEST",
        customer=CustomerProfile(
            customer_id="CUST-10001",
            name="Rohan Sharma",
            phone="+919811110001",
            timezone=timezone,
            preferred_language="en",
            dnd=dnd,
            opted_out=opted_out,
            opted_out_at=opted_out_at,
        ),
        case=CaseRecord(
            case_id="LN-100001",
            customer_id="CUST-10001",
            product="Personal Loan",
            outstanding=12450.0,
            emi_amount=4150.0,
            overdue_amount=4150.0,
            late_fee=250.0,
            due_date=dt.date(2026, 12, 5),
            last_payment_date=dt.date(2026, 11, 5),
            stage="early",
        ),
        campaign=Campaign(
            campaign_id="COLL-DEC-W1",
            lender_name=lender_name,
            category="collection",
            purpose_keywords=(
                ["loan", "emi", "overdue", "payment", "bhugtan"]
                if purpose_keywords is None
                else purpose_keywords
            ),
        ),
        call_history=[],
    )


def eval_check(
    policy_id: str,
    call: CallRecord,
    *,
    enrichment: EnrichmentSnapshot | None = None,
    catalogue: Catalogue | None = None,
) -> CheckResult:
    ensure_hard_checks_registered()
    cat = catalogue or load_catalogue("config/catalogue.yaml")
    interaction = normalise_call(call)
    ctx = AuditContext(interaction=interaction, catalogue=cat, enrichment=enrichment)
    check = get_check(policy_id)
    assert check is not None, f"Check {policy_id} is not registered"
    return check.run(ctx, cat.by_id(policy_id))
