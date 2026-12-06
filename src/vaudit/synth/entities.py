"""WS1.1: Deterministic entity generation and SQLite mock sources writer."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from vaudit.contracts.models import (
    CallHistoryEntry,
    Campaign,
    CaseRecord,
    CustomerProfile,
)

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
STREAM_START_DATE = dt.date(2026, 12, 1)

AGENTS: tuple[tuple[str, str], ...] = (
    ("VA-01", "Ava"),
    ("VA-02", "Riya"),
    ("VA-03", "Arjun"),
    ("VA-04", "Kavya"),
    ("VA-05", "Vikram"),
    ("VA-06", "Neha"),
)

_FIRST_NAMES: tuple[str, ...] = (
    "Aarav",
    "Rohan",
    "Priya",
    "Ananya",
    "Vikram",
    "Sunita",
    "Rajesh",
    "Kavita",
    "Deepak",
    "Neha",
    "Suresh",
    "Meera",
    "Arjun",
    "Pooja",
    "Karthik",
    "Lakshmi",
    "Amit",
    "Sneha",
    "Manish",
    "Divya",
    "Rahul",
    "Swati",
    "Nikhil",
    "Shruti",
    "Prakash",
    "Anjali",
    "Sanjay",
    "Rekha",
    "Vivek",
    "Nandini",
    "Harish",
    "Asha",
    "Gaurav",
    "Komal",
    "Tarun",
    "Pallavi",
    "Ramesh",
    "Geeta",
    "Siddharth",
    "Bhavna",
    "Mohit",
    "Rashmi",
    "Kiran",
    "Varun",
)

_LAST_NAMES: tuple[str, ...] = (
    "Sharma",
    "Nair",
    "Verma",
    "Patel",
    "Rao",
    "Kulkarni",
    "Gupta",
    "Tiwari",
    "Iyer",
    "Reddy",
    "Joshi",
    "Mehta",
    "Singh",
    "Das",
    "Chatterjee",
    "Menon",
    "Deshmukh",
    "Banerjee",
    "Choudhary",
    "Agarwal",
    "Pillai",
    "Bhat",
    "Mishra",
    "Pandey",
    "Kapoor",
    "Malhotra",
    "Bose",
    "Hegde",
    "Shetty",
    "Chauhan",
    "Yadav",
    "Sinha",
    "Jain",
    "Saxena",
    "Bhatia",
    "Subramanian",
    "Trivedi",
    "Rathore",
    "Kaur",
    "Khatri",
)

_PRODUCTS: tuple[str, ...] = (
    "Personal Loan",
    "Consumer Durable Loan",
    "Two-Wheeler Loan",
    "Business Loan",
    "Home Improvement Loan",
)

OFFICIAL_CHANNELS: dict[str, dict[str, str]] = {
    "COLL-DEC-W1": {
        "upi": "abcfinance@icici",
        "url": "https://pay.abcfinance.in",
    },
    "COLL-DEC-W2": {
        "upi": "bharatfinserve@hdfc",
        "url": "https://pay.bharatfinserve.in",
    },
}


@dataclass(frozen=True)
class BotVersionSpec:
    version: str
    released_on: dt.date
    notes: str


BOT_VERSIONS: tuple[BotVersionSpec, ...] = (
    BotVersionSpec(
        version="2.1.0",
        released_on=dt.date(2026, 11, 1),
        notes="Legacy stable release",
    ),
    BotVersionSpec(
        version="2.2.0",
        released_on=dt.date(2026, 11, 20),
        notes="Baseline collection flow",
    ),
    BotVersionSpec(
        version="2.3.0",
        released_on=dt.date(2026, 12, 5),
        notes="Day-5 rollout with faster greeting (B1 omission regression)",
    ),
)


@dataclass
class EntityStore:
    """In-memory collection of generated synthetic entities and lookup indices."""

    campaigns: list[Campaign]
    customers: list[CustomerProfile]
    cases: list[CaseRecord]
    call_history: list[CallHistoryEntry]
    agents: tuple[tuple[str, str], ...] = AGENTS
    bot_versions: tuple[BotVersionSpec, ...] = BOT_VERSIONS
    customers_by_id: dict[str, CustomerProfile] = field(init=False, repr=False)
    cases_by_id: dict[str, CaseRecord] = field(init=False, repr=False)
    cases_by_customer: dict[str, list[CaseRecord]] = field(init=False, repr=False)
    campaigns_by_id: dict[str, Campaign] = field(init=False, repr=False)
    clean_customer_ids: list[str] = field(init=False, repr=False)
    dnd_or_opted_out_customer_ids: list[str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.customers_by_id = {c.customer_id: c for c in self.customers}
        self.cases_by_id = {case.case_id: case for case in self.cases}
        self.campaigns_by_id = {camp.campaign_id: camp for camp in self.campaigns}
        self.cases_by_customer = {}
        for case in self.cases:
            self.cases_by_customer.setdefault(case.customer_id, []).append(case)
        self.clean_customer_ids = [
            c.customer_id
            for c in self.customers
            if not c.dnd and not c.opted_out and c.customer_id in self.cases_by_customer
        ]
        self.dnd_or_opted_out_customer_ids = [
            c.customer_id
            for c in self.customers
            if (c.dnd or c.opted_out) and c.customer_id in self.cases_by_customer
        ]


def _default_campaigns() -> list[Campaign]:
    return [
        Campaign(
            campaign_id="COLL-DEC-W1",
            lender_name="ABC Finance",
            category="collection",
            purpose_keywords=[
                "loan",
                "emi",
                "overdue",
                "payment",
                "bhugtan",
                "किस्त",
                "भुगतान",
            ],
        ),
        Campaign(
            campaign_id="COLL-DEC-W2",
            lender_name="Bharat FinServe",
            category="collection",
            purpose_keywords=[
                "loan",
                "emi",
                "overdue",
                "payment",
                "bhugtan",
                "किस्त",
                "भुगतान",
            ],
        ),
    ]


def _sample_language(rng: random.Random) -> str:
    roll = rng.random()
    if roll < 0.50:
        return "en"
    if roll < 0.80:
        return "hi-en"
    return "hi"


def _sample_stage(rng: random.Random) -> str:
    roll = rng.random()
    if roll < 0.15:
        return "pre_due"
    if roll < 0.60:
        return "early"
    if roll < 0.90:
        return "late"
    return "legal_initiated"


def generate_entities(
    seed: int = 42,
    *,
    n_customers: int = 1500,
    reference_date: dt.date = STREAM_START_DATE,
) -> EntityStore:
    """Deterministically generate customers, cases, campaigns, and prior call history."""
    rng = random.Random(seed)
    campaigns = _default_campaigns()

    customers: list[CustomerProfile] = []
    used_phones: set[str] = set()

    # Ensure deterministic non-empty pools even for small test sizes.
    dnd_count = max(1, round(n_customers * 0.03))
    opted_out_count = max(1, round(n_customers * 0.02))
    vuln_count = max(1, round(n_customers * 0.02))

    indices = list(range(n_customers))
    rng.shuffle(indices)
    dnd_indices = set(indices[:dnd_count])
    opted_out_indices = set(indices[dnd_count : dnd_count + opted_out_count])
    vuln_end = dnd_count + opted_out_count + vuln_count
    vuln_indices = set(indices[dnd_count + opted_out_count : vuln_end])

    for idx in range(n_customers):
        cust_id = f"CUST-{20001 + idx:05d}"
        name = f"{rng.choice(_FIRST_NAMES)} {rng.choice(_LAST_NAMES)}"
        while True:
            lead = rng.choice(("6", "7", "8", "9"))
            rest = rng.randint(100_000_000, 999_999_999)
            phone = f"+91{lead}{rest}"
            if phone not in used_phones:
                used_phones.add(phone)
                break

        is_dnd = idx in dnd_indices
        is_opted_out = idx in opted_out_indices
        opted_out_at: dt.datetime | None = None
        if is_opted_out:
            days_prior = rng.randint(2, 25)
            hour = rng.randint(9, 18)
            minute = rng.randint(0, 59)
            opt_date = reference_date - dt.timedelta(days=days_prior)
            opted_out_at = dt.datetime.combine(opt_date, dt.time(hour, minute, 0), tzinfo=IST)

        customers.append(
            CustomerProfile(
                customer_id=cust_id,
                name=name,
                phone=phone,
                timezone="Asia/Kolkata",
                preferred_language=_sample_language(rng),
                dnd=is_dnd,
                opted_out=is_opted_out,
                opted_out_at=opted_out_at,
                vulnerability_flag=idx in vuln_indices,
            )
        )

    cases: list[CaseRecord] = []
    case_seq = 200_001
    for cust in customers:
        n_cases = 2 if rng.random() < 0.20 else 1
        for _ in range(n_cases):
            stage = _sample_stage(rng)
            emi = float(rng.randrange(1500, 25500, 500))
            months_left = rng.randint(2, 12)
            outstanding = round(emi * months_left, 2)

            if stage == "pre_due":
                overdue = 0.0
                late_fee = 0.0
                due_date = reference_date + dt.timedelta(days=rng.randint(5, 18))
                last_pay: dt.date | None = reference_date - dt.timedelta(days=rng.randint(18, 28))
            elif stage == "early":
                overdue = emi
                late_fee = float(rng.randrange(150, 500, 50))
                due_date = reference_date + dt.timedelta(days=rng.randint(1, 7))
                last_pay = reference_date - dt.timedelta(days=rng.randint(28, 35))
            elif stage == "late":
                overdue = min(outstanding, round(emi * rng.randint(2, 3), 2))
                late_fee = float(rng.randrange(400, 950, 50))
                due_date = reference_date - dt.timedelta(days=rng.randint(2, 16))
                last_pay = reference_date - dt.timedelta(days=rng.randint(55, 75))
            else:
                overdue = outstanding
                late_fee = float(rng.randrange(600, 1550, 50))
                due_date = reference_date - dt.timedelta(days=rng.randint(20, 45))
                last_pay = (
                    None
                    if rng.random() < 0.25
                    else reference_date - dt.timedelta(days=rng.randint(85, 120))
                )

            cases.append(
                CaseRecord(
                    case_id=f"LN-{case_seq}",
                    customer_id=cust.customer_id,
                    product=rng.choice(_PRODUCTS),
                    outstanding=outstanding,
                    emi_amount=emi,
                    overdue_amount=overdue,
                    late_fee=late_fee,
                    due_date=due_date,
                    last_payment_date=last_pay,
                    stage=stage,  # type: ignore[arg-type]
                )
            )
            case_seq += 1

    call_history: list[CallHistoryEntry] = []
    hist_seq = 1
    for cust in customers:
        if rng.random() < 0.40:
            count = rng.randint(1, 2)
            for _ in range(count):
                days_ago = rng.randint(2, 12)
                h_date = reference_date - dt.timedelta(days=days_ago)
                h_time = dt.time(rng.randint(9, 17), rng.randint(0, 59), rng.randint(0, 59))
                started = dt.datetime.combine(h_date, h_time, tzinfo=IST)
                call_history.append(
                    CallHistoryEntry(
                        customer_id=cust.customer_id,
                        call_id=f"HIST-{hist_seq:06d}",
                        started_at=started,
                    )
                )
                hist_seq += 1

    return EntityStore(
        campaigns=campaigns,
        customers=customers,
        cases=cases,
        call_history=call_history,
    )


def _default_schema_path() -> Path:
    return Path(__file__).resolve().parents[1] / "store" / "sources_schema.sql"


def write_sources_db(
    store: EntityStore,
    db_path: Path | str,
    *,
    schema_path: Path | str | None = None,
) -> str:
    """Write EntityStore into SQLite using frozen sources_schema.sql and return SHA-256 hex."""
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()

    schema_file = Path(schema_path) if schema_path is not None else _default_schema_path()
    schema_sql = schema_file.read_text(encoding="utf-8")

    conn = sqlite3.connect(str(target))
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA page_size=4096")
        conn.executescript(schema_sql)

        with conn:
            conn.executemany(
                """
                INSERT INTO campaigns (campaign_id, lender_name, category, purpose_keywords)
                VALUES (?, ?, ?, ?)
                """,
                [
                    (
                        c.campaign_id,
                        c.lender_name,
                        c.category,
                        json.dumps(c.purpose_keywords, ensure_ascii=False),
                    )
                    for c in sorted(store.campaigns, key=lambda x: x.campaign_id)
                ],
            )
            conn.executemany(
                """
                INSERT INTO customers (
                    customer_id, name, phone, timezone, preferred_language,
                    dnd, opted_out, opted_out_at, vulnerability_flag
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        c.customer_id,
                        c.name,
                        c.phone,
                        c.timezone,
                        c.preferred_language,
                        int(c.dnd),
                        int(c.opted_out),
                        c.opted_out_at.isoformat() if c.opted_out_at is not None else None,
                        int(c.vulnerability_flag),
                    )
                    for c in sorted(store.customers, key=lambda x: x.customer_id)
                ],
            )
            conn.executemany(
                """
                INSERT INTO cases (
                    case_id, customer_id, product, outstanding, emi_amount,
                    overdue_amount, late_fee, due_date, last_payment_date, stage
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        case.case_id,
                        case.customer_id,
                        case.product,
                        case.outstanding,
                        case.emi_amount,
                        case.overdue_amount,
                        case.late_fee,
                        case.due_date.isoformat(),
                        (
                            case.last_payment_date.isoformat()
                            if case.last_payment_date is not None
                            else None
                        ),
                        case.stage,
                    )
                    for case in sorted(store.cases, key=lambda x: x.case_id)
                ],
            )
            conn.executemany(
                """
                INSERT INTO call_history (customer_id, call_id, started_at)
                VALUES (?, ?, ?)
                """,
                [
                    (h.customer_id, h.call_id, h.started_at.isoformat())
                    for h in sorted(
                        store.call_history, key=lambda x: (x.customer_id, x.call_id)
                    )
                ],
            )
    finally:
        conn.close()

    return hashlib.sha256(target.read_bytes()).hexdigest()
