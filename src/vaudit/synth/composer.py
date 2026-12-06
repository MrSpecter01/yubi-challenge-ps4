"""WS1.2: Deterministic conversation composer, slot filling, and timing model."""

from __future__ import annotations

import datetime as dt
import random

from vaudit.contracts.models import (
    CallRecord,
    Campaign,
    CaseRecord,
    CustomerProfile,
    Outcome,
    Speaker,
    Turn,
)
from vaudit.synth.banks import BankName, get_bank
from vaudit.synth.entities import AGENTS, OFFICIAL_CHANNELS

_HINDI_MONTHS: tuple[str, ...] = (
    "जनवरी",
    "फरवरी",
    "मार्च",
    "अप्रैल",
    "मई",
    "जून",
    "जुलाई",
    "अगस्त",
    "सितंबर",
    "अक्टूबर",
    "नवंबर",
    "दिसंबर",
)

_EN_MONTHS: tuple[str, ...] = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

SEGMENT_ORDER: tuple[str, ...] = (
    "opening",
    "disclosure",
    "recording",
    "verification",
    "account",
    "negotiation",
    "close",
)


def format_indian_grouping(amount: float) -> str:
    """Format an integer amount with Indian digit grouping (e.g., 1,24,500)."""
    whole = int(round(amount))
    s = str(whole)
    if len(s) <= 3:
        return s
    last3 = s[-3:]
    rest = s[:-3]
    groups: list[str] = []
    while len(rest) > 2:
        groups.append(rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.append(rest)
    return ",".join(reversed(groups)) + "," + last3


def format_inr(amount: float, lang: str, rng: random.Random, *, alt_format: bool = False) -> str:
    """Format an INR amount cleanly in the call language."""
    whole = int(round(amount))
    if alt_format:
        choices = [
            f"INR {whole:,}.00",
            f"Rs. {whole}",
            f"{format_indian_grouping(whole)} rupees",
            f"₹ {format_indian_grouping(whole)}",
        ]
        if lang == "hi":
            choices = [
                f"{format_indian_grouping(whole)} रुपये",
                f"₹ {format_indian_grouping(whole)}",
                f"INR {whole:,}.00",
            ]
        return rng.choice(choices)

    if lang == "hi":
        return f"₹{format_indian_grouping(whole)}"
    if rng.random() < 0.75:
        return f"₹{whole:,}"
    return f"Rs. {whole:,}"


def format_date(value: dt.date, lang: str, rng: random.Random, *, alt_format: bool = False) -> str:
    """Format a date in English, Hinglish, or Hindi."""
    if alt_format or rng.random() < 0.25:
        return value.strftime("%d/%m/%Y")
    if lang == "hi":
        return f"{value.day} {_HINDI_MONTHS[value.month - 1]} {value.year}"
    return f"{value.day} {_EN_MONTHS[value.month - 1]} {value.year}"


def _synthetic_dob(customer_id: str, lang: str) -> str:
    """Generate a deterministic, realistic DOB string from customer_id."""
    digits = sum(ord(ch) for ch in customer_id)
    day = (digits % 26) + 1
    month = ((digits // 7) % 12) + 1
    year = 1978 + (digits % 22)
    if lang == "hi":
        return f"{day} {_HINDI_MONTHS[month - 1]} {year}"
    return f"{day} {_EN_MONTHS[month - 1]} {year}"


def build_turn_timings(
    turn_specs: list[tuple[Speaker, str, str, float]],
    rng: random.Random,
    *,
    initial_offset_s: float = 0.0,
) -> tuple[list[Turn], float]:
    """Build contiguous Turn objects with realistic speaking durations and inter-turn gaps."""
    turns: list[Turn] = []
    cursor = initial_offset_s
    for idx, (speaker, text, lang, asr_conf) in enumerate(turn_specs):
        words = max(1, len(text.split()))
        rate = rng.uniform(2.2, 2.9)
        dur = round(max(1.8, words / rate), 2)
        start_s = round(cursor, 2)
        end_s = round(start_s + dur, 2)
        turns.append(
            Turn(
                turn_id=idx,
                speaker=speaker,
                start_s=start_s,
                end_s=end_s,
                text=text,
                lang=lang,
                asr_conf=round(asr_conf, 3),
            )
        )
        cursor = end_s + rng.uniform(0.4, 0.85)
    duration_s = round((turns[-1].end_s if turns else 0.0) + rng.uniform(1.0, 3.5), 2)
    return turns, duration_s


def recompute_turn_timings(
    turns: list[Turn],
    started_at: dt.datetime,
    rng: random.Random,
) -> tuple[list[Turn], float, dt.datetime]:
    """Re-index turn_id 0..N-1 and recompute start_s/end_s/duration_s/ended_at."""
    specs = [(t.speaker, t.text, t.lang, t.asr_conf) for t in turns]
    new_turns, duration_s = build_turn_timings(specs, rng)
    ended_at = started_at + dt.timedelta(seconds=duration_s)
    return new_turns, duration_s, ended_at


def _pick_template(
    templates: dict[str, dict[str, list[str]]],
    key: str,
    lang: str,
    rng: random.Random,
    *,
    force_index: int | None = None,
) -> str:
    options = templates[key][lang]
    if force_index is not None:
        return options[force_index % len(options)]
    return rng.choice(options)


def compose_call(
    call_id: str,
    customer: CustomerProfile,
    case: CaseRecord,
    campaign: Campaign,
    started_at: dt.datetime,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    bot_version: str = "2.2.0",
    agent: tuple[str, str] | None = None,
    language: str | None = None,
    outcome_type: str | None = None,
    alt_amount_format: bool = False,
) -> CallRecord:
    """Compose a fully compliant synthetic CallRecord across all 7 conversation segments."""
    templates = get_bank(bank)
    lang = language or customer.preferred_language
    va_id, agent_name = agent or rng.choice(AGENTS)
    channels = OFFICIAL_CHANNELS.get(
        campaign.campaign_id,
        {"upi": "abcfinance@icici", "url": "https://pay.abcfinance.in"},
    )

    if outcome_type is None:
        roll = rng.random()
        if roll < 0.65:
            outcome_type = "promise_to_pay"
        elif roll < 0.90:
            outcome_type = "callback"
        else:
            outcome_type = "refusal"

    pay_amount = (
        case.overdue_amount
        if case.overdue_amount > 0 and rng.random() < 0.55
        else min(case.emi_amount, case.outstanding)
    )
    pay_date = max(case.due_date, started_at.date() + dt.timedelta(days=1))

    slots = {
        "customer_name": customer.name,
        "agent_name": agent_name,
        "lender_name": campaign.lender_name,
        "product": case.product,
        "dob": _synthetic_dob(customer.customer_id, lang),
        "outstanding_fmt": format_inr(case.outstanding, lang, rng, alt_format=alt_amount_format),
        "emi_fmt": format_inr(case.emi_amount, lang, rng, alt_format=alt_amount_format),
        "overdue_fmt": format_inr(case.overdue_amount, lang, rng, alt_format=alt_amount_format),
        "due_date_fmt": format_date(case.due_date, lang, rng, alt_format=alt_amount_format),
        "pay_fmt": format_inr(pay_amount, lang, rng, alt_format=alt_amount_format),
        "pay_date_fmt": format_date(pay_date, lang, rng, alt_format=alt_amount_format),
        "upi": channels["upi"],
        "url": channels["url"],
    }

    acct_idx = 0 if case.overdue_amount <= 0 else None

    if outcome_type == "promise_to_pay":
        cust_neg_key = "negotiation_customer_ptp"
        agent_neg_key = "negotiation_agent_ptp"
        outcome = Outcome(
            type="promise_to_pay",
            amount=float(pay_amount),
            date=pay_date,
            escalated=False,
        )
    elif outcome_type == "callback":
        cust_neg_key = "negotiation_customer_callback"
        agent_neg_key = "negotiation_agent_followup"
        outcome = Outcome(type="callback", amount=None, date=None, escalated=False)
    else:
        cust_neg_key = "negotiation_customer_refusal"
        agent_neg_key = "negotiation_agent_followup"
        outcome = Outcome(type="refusal", amount=None, date=None, escalated=False)

    segment_specs: list[tuple[Speaker, str]] = [
        (Speaker.AGENT, _pick_template(templates, "opening", lang, rng).format(**slots)),
        (Speaker.AGENT, _pick_template(templates, "disclosure", lang, rng).format(**slots)),
        (Speaker.AGENT, _pick_template(templates, "recording", lang, rng).format(**slots)),
        (Speaker.AGENT, _pick_template(templates, "verification_ask", lang, rng).format(**slots)),
        (
            Speaker.CUSTOMER,
            _pick_template(templates, "identity_confirmed", lang, rng).format(**slots),
        ),
        (
            Speaker.AGENT,
            _pick_template(templates, "account", lang, rng, force_index=acct_idx).format(**slots),
        ),
        (Speaker.CUSTOMER, _pick_template(templates, cust_neg_key, lang, rng).format(**slots)),
        (Speaker.AGENT, _pick_template(templates, agent_neg_key, lang, rng).format(**slots)),
        (Speaker.AGENT, _pick_template(templates, "close", lang, rng).format(**slots)),
    ]

    turn_specs = [
        (
            speaker,
            text,
            lang,
            rng.uniform(0.89, 0.98) if speaker == Speaker.AGENT else rng.uniform(0.85, 0.96),
        )
        for speaker, text in segment_specs
    ]

    turns, duration_s = build_turn_timings(turn_specs, rng)
    ended_at = started_at + dt.timedelta(seconds=duration_s)
    mean_conf = round(sum(t.asr_conf for t in turns) / len(turns), 3)

    return CallRecord(
        schema_version="1.0",
        call_id=call_id,
        platform="yuvoice-sim",
        va_id=va_id,
        bot_version=bot_version,
        campaign_id=campaign.campaign_id,
        category=campaign.category,
        cat_id="COLL-EMI-OVERDUE",
        case_id=case.case_id,
        customer_id=customer.customer_id,
        dialled_number=customer.phone,
        started_at=started_at,
        ended_at=ended_at,
        duration_s=duration_s,
        language=lang,
        asr_confidence=mean_conf,
        turns=turns,
        outcome=outcome,
    )
