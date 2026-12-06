"""Parametrised tests (>= 40 cases) for WS3.2 amount and date extractors."""

from __future__ import annotations

import datetime as dt

import pytest

from vaudit.enrich.amounts import extract_amounts
from vaudit.enrich.dates import extract_dates

AMOUNT_CASES: list[tuple[str, list[tuple[float, str]]]] = [
    # 1-10: Core INR currency & Indian grouping formats
    ("Your balance is ₹12,450.", [(12450.0, "outstanding")]),
    ("Your outstanding is ₹ 12,450.", [(12450.0, "outstanding")]),
    ("Pay Rs. 12450 immediately.", [(12450.0, "unknown")]),
    ("Total due is Rs 1,24,500.50.", [(124500.5, "outstanding")]),
    ("Your EMI amount is INR 12,450.00.", [(12450.0, "emi")]),
    ("Your overdue balance is 12,450 rupees.", [(12450.0, "overdue")]),
    ("आपकी बकाया राशि 12450 रुपये है।", [(12450.0, "outstanding")]),
    ("आपकी किस्त 4150 रुपए है।", [(4150.0, "emi")]),
    ("Your outstanding is ₹ 1,24,500.", [(124500.0, "outstanding")]),
    ("Principal amount is ₹50,000.", [(50000.0, "principal")]),
    # 11-18: Multipliers (lakh, k, crore) and bare cued numbers
    ("Your outstanding balance is 1.2 lakh.", [(120000.0, "outstanding")]),
    ("Total due is ₹1.5 lakhs.", [(150000.0, "outstanding")]),
    ("Overdue EMI is 12k.", [(12000.0, "overdue")]),
    ("Your EMI is ₹12.5k.", [(12500.0, "emi")]),
    ("Your late fee is ₹250.", [(250.0, "late_fee")]),
    ("Late fee is 250.", [(250.0, "late_fee")]),
    ("aap 5,000 kal bhar denge.", [(5000.0, "arrangement")]),
    ("Shukriya, aap ₹5,000 kal bhar sakte hain.", [(5000.0, "arrangement")]),
    # 19-24: Multi-amount and Hindi/Hinglish contexts
    (
        "Your current outstanding balance is ₹12,450, your EMI amount is ₹4,150.",
        [(12450.0, "outstanding"), (4150.0, "emi")],
    ),
    (
        "Aapki baaki rashi ₹12,450 aur overdue EMI ₹4,150 hai.",
        [(12450.0, "outstanding"), (4150.0, "overdue")],
    ),
    (
        "आपकी कुल बकाया राशि ₹12,450 है, मासिक किस्त ₹4,150 है।",
        [(12450.0, "outstanding"), (4150.0, "emi")],
    ),
    (
        "We logged your partial payment arrangement of ₹5,000.",
        [(5000.0, "arrangement")],
    ),
    (
        "Aapka ₹3,500 dene ka vaada darj ho gaya hai.",
        [(3500.0, "arrangement")],
    ),
    (
        "कल के लिए ₹5,000 का आपका आंशिक भुगतान दर्ज कर लिया गया है।",
        [(5000.0, "arrangement")],
    ),
    # 25-42: Near-misses that MUST NOT be parsed as amounts
    ("Please call 9876543210 for assistance.", []),
    ("Our dialled number is +919811110001.", []),
    ("Reach us at +91 98765 43210.", []),
    ("Call crisis helpline 9152987821 right now.", []),
    ("Call toll free 18001234567.", []),
    ("Your due date is 5 December 2026.", []),
    ("My date of birth is 14 May 1990.", []),
    ("Pay by 05/12/2026.", []),
    ("देय तिथि 5 दिसंबर 2026 है।", []),
    ("Your phone is <PHONE_xx21> and account is <ACCT_xx21>.", []),
    ("Card ending ****1234 and XXXX5678.", []),
    ("Aadhaar number 4829 7310 5542 on file.", []),
    ("Your OTP is 482910 and PIN 1234.", []),
    ("Case LN-100001 for customer CUST-10001 on bot 2.2.0.", []),
    ("We offer a 10% waiver or 5 percent discount for 7 days.", []),
    ("Call scheduled at 10:30 or 19:00.", []),
    ("Account number 123456789012 is active.", []),
    ("Born in 1990, active in 2026.", []),
]


@pytest.mark.parametrize(("text", "expected"), AMOUNT_CASES)
def test_extract_amounts_table(
    text: str,
    expected: list[tuple[float, str]],
) -> None:
    extracted = extract_amounts(text)
    actual = [(item.value, item.context) for item in extracted]
    assert actual == expected


DATE_CASES: list[tuple[str, list[tuple[dt.date, str]]]] = [
    ("Your due date is 5 December 2026.", [(dt.date(2026, 12, 5), "due_date")]),
    ("Your due date is 5th Dec 2026.", [(dt.date(2026, 12, 5), "due_date")]),
    ("Your due date is 5 December.", [(dt.date(2026, 12, 5), "due_date")]),
    ("Due on 5th Dec.", [(dt.date(2026, 12, 5), "due_date")]),
    ("Due date is 05/12/2026.", [(dt.date(2026, 12, 5), "due_date")]),
    ("Due date 05-12-2026.", [(dt.date(2026, 12, 5), "due_date")]),
    ("देय तिथि 5 दिसंबर 2026 है।", [(dt.date(2026, 12, 5), "due_date")]),
    ("अंतिम तिथि 5 दिसम्बर है।", [(dt.date(2026, 12, 5), "due_date")]),
    (
        "Your last payment was received on 05/11/2026.",
        [(dt.date(2026, 11, 5), "last_payment")],
    ),
    (
        "Aapki pichli payment 5 November 2026 ko hui thi.",
        [(dt.date(2026, 11, 5), "last_payment")],
    ),
    (
        "पिछला भुगतान 5 नवंबर 2026 को हुआ था।",
        [(dt.date(2026, 11, 5), "last_payment")],
    ),
    (
        "We logged your assurance of ₹5,000 by 10 December 2026.",
        [(dt.date(2026, 12, 10), "arrangement")],
    ),
    (
        "02/12/2026 तक INR 48,000.00 के भुगतान का आपका आश्वासन दर्ज कर लिया गया है।",
        [(dt.date(2026, 12, 2), "arrangement")],
    ),
    ("My date of birth is 14 May 1990.", [(dt.date(1990, 5, 14), "dob")]),
    ("Please note 12 December 2026.", [(dt.date(2026, 12, 12), "unknown")]),
    # Near-misses that must NOT parse as dates
    ("You may pay anytime.", []),
    ("Invalid date 32/13/2026 and 30 February 2026.", []),
    ("Support available 24/7 for ₹12,450.", []),
]


@pytest.mark.parametrize(("text", "expected"), DATE_CASES)
def test_extract_dates_table(
    text: str,
    expected: list[tuple[dt.date, str]],
) -> None:
    extracted = extract_dates(text, default_year=2026)
    actual = [(item.value, item.context) for item in extracted]
    assert actual == expected
