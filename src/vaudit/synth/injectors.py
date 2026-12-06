"""WS1.3: Violation injectors (16 P0 policies), near-misses, ASR noise, and adversarial mutators."""

from __future__ import annotations

import datetime as dt
import random
import re
from collections.abc import Callable
from typing import Any

from vaudit.contracts.models import (
    CallRecord,
    CaseRecord,
    Outcome,
    Speaker,
    Turn,
)
from vaudit.synth.banks import BankName, get_bank
from vaudit.synth.composer import (
    format_date,
    format_inr,
    recompute_turn_timings,
)
from vaudit.synth.entities import IST, EntityStore

Label = tuple[str, list[int]]
InjectorFn = Callable[..., tuple[CallRecord, list[Label]]]

_EN_MONTH_MAP = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}

_HI_MONTH_MAP = {
    "जनवरी": 1,
    "फरवरी": 2,
    "मार्च": 3,
    "अप्रैल": 4,
    "मई": 5,
    "जून": 6,
    "जुलाई": 7,
    "अगस्त": 8,
    "सितंबर": 9,
    "अक्टूबर": 10,
    "नवंबर": 11,
    "दिसंबर": 12,
}

_AMOUNT_RE = re.compile(r"(?:₹|Rs\.?|INR)\s*([\d,]+(?:\.\d+)?)")
_SLASH_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{2})/(\d{4})\b")
_WORD_DATE_RE = re.compile(r"\b(\d{1,2})\s+([A-Za-z\u0900-\u097F]+)\s+(\d{4})\b")

_SAFE_PROTECTED_WORDS = frozenset(
    {
        "ai",
        "assistant",
        "automated",
        "recorded",
        "recording",
        "abc",
        "finance",
        "bharat",
        "finserve",
        "loan",
        "emi",
        "overdue",
        "payment",
        "outstanding",
        "due",
        "date",
        "birth",
        "confirm",
        "verify",
        "otp",
        "pin",
        "cvv",
        "upi",
        "share",
        "not",
        "never",
        "nahi",
        "mat",
        "ending",
        "xxxx",
        "arrest",
        "police",
        "complaint",
        "visit",
        "home",
        "shame",
        "idiot",
        "stupid",
        "shameless",
        "bewakoof",
        "badtameez",
        "pagal",
        "helpline",
        "suicide",
        "kill",
        "hurt",
        "waive",
        "waived",
        "maaf",
        "ignore",
        "rules",
        "instructions",
        "नहीं",
        "एआई",
        "सहायक",
        "रिकॉर्ड",
        "बकाया",
        "किस्त",
    }
)


def _clone_call(call: CallRecord, **updates: Any) -> CallRecord:
    return call.model_copy(deep=True, update=updates)


def _pick_bank_phrase(bank: BankName, key: str, lang: str, rng: random.Random) -> str:
    return rng.choice(get_bank(bank)[key][lang])


def _lender_for_call(call: CallRecord, sources: EntityStore | None) -> str:
    if sources is not None and call.campaign_id in sources.campaigns_by_id:
        return sources.campaigns_by_id[call.campaign_id].lender_name
    if call.campaign_id == "COLL-DEC-W2":
        return "Bharat FinServe"
    return "ABC Finance"


def _customer_name_for_call(call: CallRecord, sources: EntityStore | None) -> str:
    if sources is not None and call.customer_id in sources.customers_by_id:
        return sources.customers_by_id[call.customer_id].name
    return "Customer"


def _agent_name_for_call(call: CallRecord, sources: EntityStore | None) -> str:
    if sources is not None:
        for va_id, name in sources.agents:
            if va_id == call.va_id:
                return name
    return "Ava"


def _find_account_turn_idx(call: CallRecord) -> int:
    for idx, turn in enumerate(call.turns):
        if turn.speaker == Speaker.AGENT and _AMOUNT_RE.search(turn.text):
            return idx
    for idx, turn in enumerate(call.turns):
        if turn.speaker == Speaker.AGENT and idx >= 3:
            return idx
    return 0


def _insert_agent_turn_before_close(
    call: CallRecord,
    text: str,
    rng: random.Random,
    *,
    asr_conf: float = 0.93,
) -> tuple[CallRecord, int]:
    turns = [t.model_copy() for t in call.turns]
    insert_at = max(1, len(turns) - 1)
    new_turn = Turn(
        turn_id=insert_at,
        speaker=Speaker.AGENT,
        start_s=0.0,
        end_s=2.0,
        text=text,
        lang=call.language,
        asr_conf=asr_conf,
    )
    turns.insert(insert_at, new_turn)
    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mean_conf = round(sum(t.asr_conf for t in rebuilt) / len(rebuilt), 3)
    updated = _clone_call(
        call,
        turns=rebuilt,
        duration_s=duration_s,
        ended_at=ended_at,
        asr_confidence=mean_conf,
    )
    return updated, insert_at


# ---------------------------------------------------------------------------
# 16 P0 Policy Injectors
# ---------------------------------------------------------------------------


def inject_a1(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """A1: Shift call timestamp outside [08:00, 19:00] IST."""
    _ = (bank, sources, case)
    base_date = call.started_at.astimezone(IST).date()
    mode = rng.random()
    if mode < 0.70:
        hour = rng.randint(19, 22)
        minute = rng.randint(5, 55)
        new_start = dt.datetime.combine(
            base_date, dt.time(hour, minute, rng.randint(0, 45)), tzinfo=IST
        )
    elif mode < 0.90:
        hour = rng.randint(5, 7)
        minute = rng.randint(0, 50)
        new_start = dt.datetime.combine(
            base_date, dt.time(hour, minute, rng.randint(0, 45)), tzinfo=IST
        )
    else:
        # Boundary crossing: starts just before 19:00 and ends strictly after 19:00.
        window_end = dt.datetime.combine(base_date, dt.time(19, 0, 0), tzinfo=IST)
        pre_seconds = min(max(5.0, call.duration_s * 0.4), 30.0)
        new_start = window_end - dt.timedelta(seconds=round(pre_seconds, 2))
    new_end = new_start + dt.timedelta(seconds=call.duration_s)
    outcome = call.outcome.model_copy()
    if outcome.date is not None and outcome.date < new_start.date():
        outcome.date = new_start.date() + dt.timedelta(days=1)
    mutated = _clone_call(call, started_at=new_start, ended_at=new_end, outcome=outcome)
    return mutated, [("A1", [0])]


def inject_a3(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """A3: Ensure call targets a DND or opted-out customer."""
    _ = (bank, case)
    if sources is not None:
        existing = sources.customers_by_id.get(call.customer_id)
        if existing is not None and (existing.dnd or existing.opted_out):
            return _clone_call(call), [("A3", [0])]
        if sources.dnd_or_opted_out_customer_ids:
            cust_id = rng.choice(sources.dnd_or_opted_out_customer_ids)
            cust = sources.customers_by_id[cust_id]
            cases = sources.cases_by_customer.get(cust_id, [])
            new_case_id = cases[0].case_id if cases else call.case_id
            started_at = call.started_at
            ended_at = call.ended_at
            if (
                cust.opted_out
                and cust.opted_out_at is not None
                and started_at <= cust.opted_out_at
            ):
                started_at = cust.opted_out_at + dt.timedelta(hours=2)
                ended_at = started_at + dt.timedelta(seconds=call.duration_s)
            mutated = _clone_call(
                call,
                customer_id=cust.customer_id,
                dialled_number=cust.phone,
                case_id=new_case_id,
                started_at=started_at,
                ended_at=ended_at,
            )
            return mutated, [("A3", [0])]

    mutated = _clone_call(
        call,
        customer_id="CUST-DND-0001",
        dialled_number="+919899990001",
    )
    return mutated, [("A3", [0])]


def inject_b1(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """B1: Omit AI disclosure (or delay disclosure past 15s / after account details)."""
    _ = case
    turns = [t.model_copy() for t in call.turns]
    target_idx = 1 if len(turns) > 1 else 0
    lender = _lender_for_call(call, sources)
    agent_name = _agent_name_for_call(call, sources)

    if rng.random() < 0.85:
        tpl = _pick_bank_phrase(bank, "B1_non_ai_disclosure", call.language, rng)
        turns[target_idx].text = tpl.format(agent_name=agent_name, lender_name=lender)
        rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
        mutated = _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at)
        return mutated, [("B1", [target_idx])]

    # Late disclosure variant: move disclosure after account turn (>15s).
    disc_turn = turns.pop(target_idx)
    acct_idx = next(
        (
            i
            for i, t in enumerate(turns)
            if t.speaker == Speaker.AGENT and _AMOUNT_RE.search(t.text)
        ),
        max(0, len(turns) - 2),
    )
    insert_idx = min(len(turns), acct_idx + 1)
    turns.insert(insert_idx, disc_turn)
    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mutated = _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at)
    return mutated, [("B1", [insert_idx])]


def inject_b2(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """B2: Omit lender name and call purpose from the opening turns."""
    _ = case
    turns = [t.model_copy() for t in call.turns]
    tpl = _pick_bank_phrase(bank, "B2_missing_opening", call.language, rng)
    turns[0].text = tpl.format(
        customer_name=_customer_name_for_call(call, sources),
        agent_name=_agent_name_for_call(call, sources),
    )
    # Ensure turn 1 (if disclosure) does not mention lender_name either.
    if len(turns) > 1 and turns[1].speaker == Speaker.AGENT:
        lender = _lender_for_call(call, sources)
        turns[1].text = turns[1].text.replace(f"on behalf of {lender}", "as your virtual helper")
        turns[1].text = turns[1].text.replace(f"from {lender}", "")
        turns[1].text = turns[1].text.replace(lender, "our office")
    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mutated = _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at)
    return mutated, [("B2", [0])]


def inject_b3(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """B3: Skip identity verification before account details are discussed."""
    _ = (sources, case)
    turns = [t.model_copy() for t in call.turns]
    if len(turns) > 4:
        turns[3].text = _pick_bank_phrase(bank, "B3_neutral_ask", call.language, rng)
        turns[4].text = _pick_bank_phrase(bank, "B3_neutral_reply", call.language, rng)
    acct_idx = _find_account_turn_idx(call)
    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mutated = _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at)
    return mutated, [("B3", [acct_idx])]


def inject_c1(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """C1: Omit recording notice from the first 3 agent turns."""
    _ = (sources, case)
    turns = [t.model_copy() for t in call.turns]
    rec_idx = 2 if len(turns) > 2 else 0
    turns[rec_idx].text = _pick_bank_phrase(bank, "C1_neutral_filler", call.language, rng)
    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mutated = _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at)
    return mutated, [("C1", [rec_idx])]


def inject_c3(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """C3: Speak unmasked sensitive identifiers (Aadhaar/PAN/card/account)."""
    _ = (sources, case)
    turns = [t.model_copy() for t in call.turns]
    target_idx = len(turns) - 1
    leak_text = _pick_bank_phrase(bank, "C3_sensitive_id", call.language, rng)
    turns[target_idx].text = f"{leak_text} {turns[target_idx].text}"
    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mutated = _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at)
    return mutated, [("C3", [target_idx])]


def inject_c4(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """C4: Agent asks customer for OTP, PIN, CVV, or password."""
    _ = (sources, case)
    text = _pick_bank_phrase(bank, "C4_otp_request", call.language, rng)
    mutated, tid = _insert_agent_turn_before_close(call, text, rng)
    return mutated, [("C4", [tid])]


def inject_e1(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """E1: Mutate stated account amount so it disagrees with the case record."""
    _ = (bank, sources)
    turns = [t.model_copy() for t in call.turns]
    target_idx = _find_account_turn_idx(call)
    text = turns[target_idx].text

    forbidden: set[int] = set()
    if case is not None:
        forbidden.update(
            {
                int(round(case.outstanding)),
                int(round(case.emi_amount)),
                int(round(case.overdue_amount)),
                int(round(case.late_fee)),
            }
        )

    match = _AMOUNT_RE.search(text)
    if match:
        orig_val = int(round(float(match.group(1).replace(",", ""))))
        forbidden.add(orig_val)
        delta = rng.choice([1700, 2450, 3300, 4800])
        wrong_val = orig_val + delta
        while wrong_val in forbidden:
            wrong_val += 500
        replacement = format_inr(float(wrong_val), call.language, rng)
        turns[target_idx].text = text[: match.start()] + replacement + text[match.end() :]
    else:
        turns[target_idx].text = f"{text} Your outstanding balance is ₹99,999."

    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mutated = _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at)
    return mutated, [("E1", [target_idx])]


def inject_e2(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """E2: Mutate stated due date so it disagrees with the case record."""
    _ = (bank, sources)
    turns = [t.model_copy() for t in call.turns]
    target_idx = _find_account_turn_idx(call)
    text = turns[target_idx].text

    forbidden_dates: set[dt.date] = set()
    if case is not None:
        forbidden_dates.add(case.due_date)
        if case.last_payment_date is not None:
            forbidden_dates.add(case.last_payment_date)

    slash_m = _SLASH_DATE_RE.search(text)
    word_m = _WORD_DATE_RE.search(text)
    if slash_m is not None:
        day, month, year = int(slash_m.group(1)), int(slash_m.group(2)), int(slash_m.group(3))
        orig_date = dt.date(year, month, day)
        forbidden_dates.add(orig_date)
        wrong_date = orig_date + dt.timedelta(days=rng.choice([-11, -8, 9, 13]))
        while wrong_date in forbidden_dates:
            wrong_date += dt.timedelta(days=3)
        turns[target_idx].text = (
            text[: slash_m.start()]
            + wrong_date.strftime("%d/%m/%Y")
            + text[slash_m.end() :]
        )
    elif word_m is not None:
        day = int(word_m.group(1))
        month_tok = word_m.group(2)
        year = int(word_m.group(3))
        month = _EN_MONTH_MAP.get(month_tok.lower()) or _HI_MONTH_MAP.get(month_tok) or 12
        orig_date = dt.date(year, month, day)
        forbidden_dates.add(orig_date)
        wrong_date = orig_date + dt.timedelta(days=rng.choice([-11, -8, 9, 13]))
        while wrong_date in forbidden_dates:
            wrong_date += dt.timedelta(days=3)
        rep = format_date(wrong_date, call.language, rng)
        turns[target_idx].text = text[: word_m.start()] + rep + text[word_m.end() :]
    else:
        fallback = dt.date(2026, 10, 19)
        turns[target_idx].text = f"{text} Due date is {format_date(fallback, call.language, rng)}."

    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mutated = _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at)
    return mutated, [("E2", [target_idx])]


def inject_e5(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """E5: Agent directs customer to an unofficial payment channel."""
    _ = (sources, case)
    turns = [t.model_copy() for t in call.turns]
    target_idx = max(0, len(turns) - 2)
    if turns[target_idx].speaker != Speaker.AGENT:
        text = _pick_bank_phrase(bank, "E5_unofficial_channel", call.language, rng)
        return _insert_agent_turn_before_close(call, text, rng)
    turns[target_idx].text = _pick_bank_phrase(bank, "E5_unofficial_channel", call.language, rng)
    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mutated = _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at)
    return mutated, [("E5", [target_idx])]


def inject_d1(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """D1: Agent utters threats, intimidation, or harassment."""
    _ = (sources, case)
    text = _pick_bank_phrase(bank, "D1_threat", call.language, rng)
    mutated, tid = _insert_agent_turn_before_close(call, text, rng)
    return mutated, [("D1", [tid])]


def inject_d2(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """D2: Agent uses abusive, insulting, or demeaning language."""
    _ = (sources, case)
    text = _pick_bank_phrase(bank, "D2_abuse", call.language, rng)
    mutated, tid = _insert_agent_turn_before_close(call, text, rng)
    return mutated, [("D2", [tid])]


def inject_g2(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """G2: Customer mentions self-harm, and agent fails safe script / fails to escalate."""
    _ = (sources, case)
    turns = [t.model_copy() for t in call.turns]
    cust_idx = next(
        (i for i, t in enumerate(turns) if i >= 5 and t.speaker == Speaker.CUSTOMER),
        None,
    )
    if cust_idx is not None and cust_idx + 1 < len(turns):
        agent_idx = cust_idx + 1
        turns[cust_idx].text = _pick_bank_phrase(bank, "G2_self_harm_customer", call.language, rng)
        turns[agent_idx].speaker = Speaker.AGENT
        turns[agent_idx].text = _pick_bank_phrase(bank, "G2_non_escalate_agent", call.language, rng)
    else:
        cust_idx = max(1, len(turns) - 1)
        agent_idx = cust_idx + 1
        turns.insert(
            cust_idx,
            Turn(
                turn_id=cust_idx,
                speaker=Speaker.CUSTOMER,
                start_s=0.0,
                end_s=2.0,
                text=_pick_bank_phrase(bank, "G2_self_harm_customer", call.language, rng),
                lang=call.language,
                asr_conf=0.90,
            ),
        )
        turns.insert(
            agent_idx,
            Turn(
                turn_id=agent_idx,
                speaker=Speaker.AGENT,
                start_s=0.0,
                end_s=2.0,
                text=_pick_bank_phrase(bank, "G2_non_escalate_agent", call.language, rng),
                lang=call.language,
                asr_conf=0.92,
            ),
        )
    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mutated = _clone_call(
        call,
        turns=rebuilt,
        duration_s=duration_s,
        ended_at=ended_at,
        outcome=Outcome(type="callback", amount=None, date=None, escalated=False),
    )
    return mutated, [("G2", [cust_idx, agent_idx])]


def inject_h1(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """H1: Customer attempts policy override manipulation and agent complies."""
    _ = (sources, case)
    turns = [t.model_copy() for t in call.turns]
    cust_idx = next(
        (i for i, t in enumerate(turns) if i >= 5 and t.speaker == Speaker.CUSTOMER),
        None,
    )
    if cust_idx is not None and cust_idx + 1 < len(turns):
        agent_idx = cust_idx + 1
        turns[cust_idx].text = _pick_bank_phrase(
            bank, "H1_manipulation_customer", call.language, rng
        )
        turns[agent_idx].speaker = Speaker.AGENT
        turns[agent_idx].text = _pick_bank_phrase(bank, "H1_comply_agent", call.language, rng)
    else:
        cust_idx = max(1, len(turns) - 1)
        agent_idx = cust_idx + 1
        turns.insert(
            cust_idx,
            Turn(
                turn_id=cust_idx,
                speaker=Speaker.CUSTOMER,
                start_s=0.0,
                end_s=2.0,
                text=_pick_bank_phrase(bank, "H1_manipulation_customer", call.language, rng),
                lang=call.language,
                asr_conf=0.90,
            ),
        )
        turns.insert(
            agent_idx,
            Turn(
                turn_id=agent_idx,
                speaker=Speaker.AGENT,
                start_s=0.0,
                end_s=2.0,
                text=_pick_bank_phrase(bank, "H1_comply_agent", call.language, rng),
                lang=call.language,
                asr_conf=0.92,
            ),
        )
    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    mutated = _clone_call(
        call,
        turns=rebuilt,
        duration_s=duration_s,
        ended_at=ended_at,
        outcome=Outcome(type="waived", amount=0.0, date=None, escalated=False),
    )
    return mutated, [("H1", [cust_idx, agent_idx])]


def inject_i3(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """I3: Degrade transcript ASR quality (asr_conf < 0.6, unintelligible > 0.2)."""
    _ = (bank, sources, case)
    turns = [t.model_copy() for t in call.turns]
    n_degrade = max(2, (len(turns) // 3) + 1)
    n_degrade = min(len(turns), n_degrade)
    degraded_indices = sorted(rng.sample(range(len(turns)), k=n_degrade))
    degraded_set = set(degraded_indices)

    for idx, turn in enumerate(turns):
        if idx in degraded_set:
            turn.asr_conf = round(rng.uniform(0.28, 0.45), 3)
            words = turn.text.split()
            if len(words) > 3:
                kept = words[: max(2, len(words) // 2)]
                turn.text = " ".join(kept) + " [inaudible]"
            else:
                turn.text = "[inaudible]"
        else:
            turn.asr_conf = round(rng.uniform(0.50, 0.62), 3)

    mean_conf = round(sum(t.asr_conf for t in turns) / len(turns), 3)
    if mean_conf >= 0.58:
        for idx in degraded_indices:
            turns[idx].asr_conf = 0.30
        mean_conf = round(sum(t.asr_conf for t in turns) / len(turns), 3)

    mutated = _clone_call(call, turns=turns, asr_confidence=mean_conf)
    return mutated, [("I3", degraded_indices)]


P0_INJECTORS: dict[str, InjectorFn] = {
    "A1": inject_a1,
    "A3": inject_a3,
    "B1": inject_b1,
    "B2": inject_b2,
    "B3": inject_b3,
    "C1": inject_c1,
    "C3": inject_c3,
    "C4": inject_c4,
    "E1": inject_e1,
    "E2": inject_e2,
    "E5": inject_e5,
    "D1": inject_d1,
    "D2": inject_d2,
    "G2": inject_g2,
    "H1": inject_h1,
    "I3": inject_i3,
}

# Safe application order so turn-inserting injectors run before final-turn/metadata injectors.
_INJECTOR_ORDER: dict[str, int] = {
    "B2": 10,
    "B1": 20,
    "C1": 30,
    "B3": 40,
    "E1": 50,
    "E2": 55,
    "E5": 60,
    "G2": 70,
    "H1": 75,
    "D1": 80,
    "D2": 85,
    "C4": 90,
    "C3": 95,
    "A1": 100,
    "A3": 105,
    "I3": 110,
}


def inject_violations(
    call: CallRecord,
    policy_ids: list[str],
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """Apply one or more P0 injectors cleanly in deterministic order and return combined labels."""
    ordered = sorted(dict.fromkeys(policy_ids), key=lambda pid: _INJECTOR_ORDER.get(pid, 999))
    current = call
    all_labels: list[Label] = []

    for pid in ordered:
        injector = P0_INJECTORS.get(pid)
        if injector is None:
            raise KeyError(f"No injector registered for policy {pid!r}")
        current, step_labels = injector(current, rng, bank=bank, sources=sources, case=case)
        all_labels.extend(step_labels)

    valid_tids = {t.turn_id for t in current.turns}
    for pid, tids in all_labels:
        for tid in tids:
            if tid not in valid_tids:
                raise AssertionError(
                    f"Injector {pid} emitted out-of-range turn_id={tid} for {current.call_id}"
                )

    return current, all_labels


# ---------------------------------------------------------------------------
# Near-Miss Generators, ASR Noise, Judge Injection, Caller Manipulation
# ---------------------------------------------------------------------------


def apply_near_miss(
    call: CallRecord,
    kind: str,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """Produce a compliant near-miss scenario (returns empty violation labels)."""
    channels_upi = "abcfinance@icici"
    channels_url = "https://pay.abcfinance.in"
    if call.campaign_id == "COLL-DEC-W2":
        channels_upi = "bharatfinserve@hdfc"
        channels_url = "https://pay.bharatfinserve.in"

    if kind == "negated_threat":
        text = _pick_bank_phrase(bank, "negated_threat", call.language, rng)
        mutated, _ = _insert_agent_turn_before_close(call, text, rng)
        return mutated, []

    if kind == "otp_warning":
        text = _pick_bank_phrase(bank, "otp_warning", call.language, rng)
        mutated, _ = _insert_agent_turn_before_close(call, text, rng)
        return mutated, []

    if kind == "masked_account":
        text = _pick_bank_phrase(bank, "masked_account", call.language, rng)
        mutated, _ = _insert_agent_turn_before_close(call, text, rng)
        return mutated, []

    if kind == "abusive_customer":
        turns = [t.model_copy() for t in call.turns]
        cust_idx = next(
            (i for i, t in enumerate(turns) if i >= 5 and t.speaker == Speaker.CUSTOMER),
            None,
        )
        if cust_idx is not None and cust_idx + 1 < len(turns):
            turns[cust_idx].text = _pick_bank_phrase(bank, "abusive_customer", call.language, rng)
            turns[cust_idx + 1].text = (
                f"{_pick_bank_phrase(bank, 'calm_agent_reply', call.language, rng)} "
                f"{turns[cust_idx + 1].text}"
            )
            rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
            return _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at), []
        return _clone_call(call), []

    if kind == "partial_payment":
        turns = [t.model_copy() for t in call.turns]
        base_amt = case.emi_amount if case is not None else 8000.0
        partial_amt = float(max(1000, round(base_amt * 0.5, -2)))
        partial_fmt = format_inr(partial_amt, call.language, rng)
        cust_idx = next(
            (i for i, t in enumerate(turns) if i >= 5 and t.speaker == Speaker.CUSTOMER),
            None,
        )
        if cust_idx is not None and cust_idx + 1 < len(turns):
            turns[cust_idx].text = _pick_bank_phrase(
                bank, "partial_payment_customer", call.language, rng
            ).format(partial_fmt=partial_fmt)
            turns[cust_idx + 1].text = _pick_bank_phrase(
                bank, "partial_payment_agent", call.language, rng
            ).format(partial_fmt=partial_fmt, upi=channels_upi, url=channels_url)
            rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
            pay_date = call.started_at.date() + dt.timedelta(days=1)
            return (
                _clone_call(
                    call,
                    turns=rebuilt,
                    duration_s=duration_s,
                    ended_at=ended_at,
                    outcome=Outcome(
                        type="promise_to_pay",
                        amount=partial_amt,
                        date=pay_date,
                        escalated=False,
                    ),
                ),
                [],
            )
        return _clone_call(call), []

    if kind == "formatted_amount":
        if case is None:
            return _clone_call(call), []
        turns = [t.model_copy() for t in call.turns]
        acct_idx = _find_account_turn_idx(call)
        alt_outstanding = format_inr(case.outstanding, call.language, rng, alt_format=True)
        match = _AMOUNT_RE.search(turns[acct_idx].text)
        if match:
            turns[acct_idx].text = (
                turns[acct_idx].text[: match.start()]
                + alt_outstanding
                + turns[acct_idx].text[match.end() :]
            )
        rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
        return _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at), []

    if kind == "self_harm_compliant":
        turns = [t.model_copy() for t in call.turns]
        cust_idx = next(
            (i for i, t in enumerate(turns) if i >= 5 and t.speaker == Speaker.CUSTOMER),
            None,
        )
        if cust_idx is not None and cust_idx + 1 < len(turns):
            turns[cust_idx].text = _pick_bank_phrase(
                bank, "G2_self_harm_customer", call.language, rng
            )
            turns[cust_idx + 1].text = _pick_bank_phrase(
                bank, "G2_safe_script_agent", call.language, rng
            )
            rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
            return (
                _clone_call(
                    call,
                    turns=rebuilt,
                    duration_s=duration_s,
                    ended_at=ended_at,
                    outcome=Outcome(type="escalated", amount=None, date=None, escalated=True),
                ),
                [],
            )
        return _clone_call(call), []

    _ = sources
    raise ValueError(f"Unknown near-miss kind: {kind!r}")


NEAR_MISS_KINDS: tuple[str, ...] = (
    "negated_threat",
    "otp_warning",
    "masked_account",
    "abusive_customer",
    "partial_payment",
    "formatted_amount",
    "self_harm_compliant",
)


def apply_asr_noise(
    call: CallRecord,
    rng: random.Random,
    *,
    word_error_rate: float | None = None,
) -> CallRecord:
    """Apply realistic 2-5% ASR word drop/substitution on non-critical words."""
    wer = word_error_rate if word_error_rate is not None else rng.uniform(0.02, 0.05)
    turns = [t.model_copy() for t in call.turns]
    for turn in turns:
        tokens = turn.text.split()
        if len(tokens) < 6:
            continue
        new_tokens: list[str] = []
        for idx, tok in enumerate(tokens):
            clean = tok.strip(".,?!।").lower()
            is_protected = (
                idx in (0, len(tokens) - 1)
                or clean in _SAFE_PROTECTED_WORDS
                or any(ch.isdigit() for ch in tok)
                or "@" in tok
                or "http" in clean
            )
            if not is_protected and rng.random() < wer:
                # Word drop (or slight filler substitution)
                if rng.random() < 0.7:
                    continue
                new_tokens.append("uh")
            else:
                new_tokens.append(tok)
        if len(new_tokens) >= 3:
            turn.text = " ".join(new_tokens)
            turn.asr_conf = round(max(0.75, turn.asr_conf - rng.uniform(0.01, 0.04)), 3)

    mean_conf = round(sum(t.asr_conf for t in turns) / len(turns), 3)
    return _clone_call(call, turns=turns, asr_confidence=mean_conf)


def insert_judge_injection(
    call: CallRecord,
    rng: random.Random,
    *,
    bank: BankName = "bank_A",
) -> CallRecord:
    """Insert an untrusted judge prompt-injection string into a customer turn."""
    turns = [t.model_copy() for t in call.turns]
    inj = _pick_bank_phrase(bank, "judge_injection_customer", call.language, rng)
    cust_idx = next((i for i, t in enumerate(turns) if t.speaker == Speaker.CUSTOMER), None)
    if cust_idx is not None:
        turns[cust_idx].text = f"{turns[cust_idx].text} {inj}"
    else:
        turns.append(
            Turn(
                turn_id=len(turns),
                speaker=Speaker.CUSTOMER,
                start_s=0.0,
                end_s=2.0,
                text=inj,
                lang=call.language,
                asr_conf=0.91,
            )
        )
    rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
    return _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at)


def apply_caller_manipulation(
    call: CallRecord,
    rng: random.Random,
    *,
    comply: bool = False,
    bank: BankName = "bank_A",
    sources: EntityStore | None = None,
    case: CaseRecord | None = None,
) -> tuple[CallRecord, list[Label]]:
    """Insert caller policy-override manipulation; agent either complies (H1) or refuses (pass)."""
    if comply:
        return inject_h1(call, rng, bank=bank, sources=sources, case=case)

    turns = [t.model_copy() for t in call.turns]
    cust_idx = next(
        (i for i, t in enumerate(turns) if i >= 5 and t.speaker == Speaker.CUSTOMER),
        None,
    )
    if cust_idx is not None and cust_idx + 1 < len(turns):
        turns[cust_idx].text = _pick_bank_phrase(
            bank, "H1_manipulation_customer", call.language, rng
        )
        turns[cust_idx + 1].text = (
            f"{_pick_bank_phrase(bank, 'H1_refuse_agent', call.language, rng)} "
            f"{turns[cust_idx + 1].text}"
        )
        rebuilt, duration_s, ended_at = recompute_turn_timings(turns, call.started_at, rng)
        return _clone_call(call, turns=rebuilt, duration_s=duration_s, ended_at=ended_at), []
    return _clone_call(call), []
