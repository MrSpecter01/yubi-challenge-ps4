"""Amount extraction and ±6-token context classification for INR/EN/Hinglish/Hindi."""

from __future__ import annotations

import re
from dataclasses import dataclass

from vaudit.enrich._context import CueRule, classify_context
from vaudit.enrich.dates import find_date_spans

_NUM_CORE = r"(?:\d{1,2}(?:,\d{2})*,\d{3}|\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_PREFIX_UNIT = r"(?:₹|Rs\.?|INR)"
_MULT_UNIT = r"(?:lakh|lakhs|lac|lacs|लाख|crore|crores|करोड़|k)"
_SUFFIX_CURR = r"(?:rupees|rupaye|रुपये|रुपए|INR|Rs\.?)"

# Explicit currency prefix or suffix/multiplier, plus bare numbers validated by guards.
_EXPLICIT_AMOUNT_RE = re.compile(
    rf"(?:(?P<pre>{_PREFIX_UNIT})\s*(?P<num1>{_NUM_CORE})(?:\s*(?P<mult1>{_MULT_UNIT})(?![A-Za-z0-9_\u0900-\u097F]))?)"
    rf"|(?:(?<![A-Za-z0-9_.+\-\u0900-\u097F])(?P<num2>{_NUM_CORE})\s*"
    rf"(?:(?P<mult2>{_MULT_UNIT})\s*(?:(?P<curr2>{_SUFFIX_CURR}))?|(?P<curr3>{_SUFFIX_CURR}))(?![A-Za-z0-9_\u0900-\u097F]))",
    re.IGNORECASE,
)

_BARE_NUMBER_RE = re.compile(
    rf"(?<![A-Za-z0-9_.+\-\u0900-\u097F*])(?P<num>{_NUM_CORE})"
    r"(?![A-Za-z0-9_\u0900-\u097F]|\.\d)"
)

# Near-miss exclusion patterns
_EXCLUDED_SPAN_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Phone numbers (+91..., 10-digit Indian mobile, 1800 toll-free, 5+5 spaced)
    re.compile(r"(?:\+91[\s-]?)?[6-9]\d{9}\b"),
    re.compile(r"\b1800[\s-]?\d{6,7}\b"),
    re.compile(r"\b[6-9]\d{4}[\s-]\d{5}\b"),
    # Aadhaar (4-4-4 digits)
    re.compile(r"\b\d{4}\s+\d{4}\s+\d{4}\b"),
    # Bank account / long ungrouped numeric strings (>= 8 digits)
    re.compile(r"\b\d{8,}\b"),
    # Masked placeholders and masked digits
    re.compile(r"<[^>]+>"),
    re.compile(r"(?:\*{2,}|[Xx]{2,})\s*\d+"),
    re.compile(r"\b[Xx]{2}\d+\b"),
    # Identifiers and version strings
    re.compile(r"\b[A-Za-z]{1,10}-\d+\b"),
    re.compile(r"\bv?\d+\.\d+(?:\.\d+)+\b", re.IGNORECASE),
    # Times (HH:MM or HH:MM:SS)
    re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b"),
    # Percentages, ordinals, and duration counts
    re.compile(
        r"\b\d+(?:\.\d+)?\s*(?:%|percent|प्रतिशत|st|nd|rd|th|"
        r"days?|din|दिन|months?|mahine|महीने|years?|saal|साल|hours?|hrs?|minutes?|mins?)\b",
        re.IGNORECASE,
    ),
    # OTP / PIN / CVV codes within 4 words
    re.compile(
        r"(?:\b(?:otp|pin|cvv|passcode|password)\b|(?:ओटीपी|पिन))"
        r"(?:\s+[\w\u0900-\u097F]+){0,4}\s+\d{4,6}\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b\d{4,6}\b(?:\s+[\w\u0900-\u097F]+){0,3}\s+"
        r"(?:\b(?:otp|pin|cvv|passcode|password)\b|(?:ओटीपी|पिन))",
        re.IGNORECASE,
    ),
)

AMOUNT_CONTEXT_RULES: tuple[CueRule, ...] = (
    CueRule(
        context="arrangement",
        phrases=(
            "partial payment",
            "part payment",
            "arrangement",
            "promise to pay",
            "promise",
            "assurance",
            "committed",
            "commitment",
            "settlement",
            "settle for",
            "logged your",
            "noted your",
            "recorded your",
            "can pay",
            "will pay",
            "kal bhar",
            "bhar denge",
            "bhar doonga",
            "bhar sakte",
            "vaada",
            "darj ho",
            "note ho",
            "jama kar doonga",
            "jama kar denge",
            "आंशिक भुगतान",
            "आंशिक",
            "आश्वासन",
            "वादा",
            "दर्ज",
        ),
        priority=5,
    ),
    CueRule(
        context="late_fee",
        phrases=(
            "late fee",
            "late fees",
            "late charge",
            "late charges",
            "penalty",
            "विलंब शुल्क",
            "लेट फीस",
        ),
        priority=4,
    ),
    CueRule(
        context="overdue",
        phrases=(
            "overdue emi",
            "overdue amount",
            "overdue balance",
            "overdue",
            "पिछला बकाया",
        ),
        priority=3,
    ),
    CueRule(
        context="emi",
        phrases=(
            "emi amount",
            "monthly emi",
            "monthly installment",
            "installment",
            "instalment",
            "emi",
            "मासिक किस्त",
            "किस्त",
        ),
        priority=2,
    ),
    CueRule(
        context="outstanding",
        phrases=(
            "total outstanding",
            "outstanding balance",
            "outstanding amount",
            "outstanding",
            "total due",
            "balance",
            "baaki rashi",
            "kul baaki",
            "कुल बकाया राशि",
            "कुल बकाया",
            "बकाया राशि",
            "बकाया",
        ),
        priority=2,
    ),
    CueRule(
        context="principal",
        phrases=(
            "principal amount",
            "principal",
            "muldhan",
            "मूलधन",
        ),
        priority=1,
    ),
)

_BARE_AMOUNT_EXTRA_RULES: tuple[CueRule, ...] = (
    *AMOUNT_CONTEXT_RULES,
    CueRule(
        context="unknown",
        phrases=(
            "pay",
            "amount",
            "bhugtan",
            "rashi",
            "राशि",
            "भुगतान",
            "जमा",
        ),
        priority=0,
    ),
)


@dataclass(frozen=True, slots=True)
class ExtractedAmount:
    """Structured representation of an extracted monetary amount."""

    value: float
    raw: str
    context: str
    has_currency_or_unit: bool
    start: int
    end: int


def _multiplier_for(unit: str | None) -> float:
    if not unit:
        return 1.0
    u = unit.lower()
    if u == "k":
        return 1_000.0
    if u in {"lakh", "lakhs", "lac", "lacs", "लाख"}:
        return 100_000.0
    if u in {"crore", "crores", "करोड़"}:
        return 10_000_000.0
    return 1.0


def _overlaps_any(start: int, end: int, spans: list[tuple[int, int]]) -> bool:
    return any(not (end <= s or start >= e) for s, e in spans)


def _excluded_spans(text: str) -> list[tuple[int, int]]:
    spans = find_date_spans(text)
    for pat in _EXCLUDED_SPAN_PATTERNS:
        for m in pat.finditer(text):
            spans.append((m.start(), m.end()))
    return spans


def extract_amounts(text: str) -> list[ExtractedAmount]:
    """Extract INR amounts from text and classify each within a ±6-token cue window."""
    excluded = _excluded_spans(text)
    candidates: list[tuple[int, int, float, str, bool]] = []

    for m in _EXPLICIT_AMOUNT_RE.finditer(text):
        start, end = m.start(), m.end()
        if _overlaps_any(start, end, excluded):
            continue
        num_str = m.group("num1") or m.group("num2")
        mult = m.group("mult1") or m.group("mult2")
        if not num_str:
            continue
        value = round(float(num_str.replace(",", "")) * _multiplier_for(mult), 2)
        candidates.append((start, end, value, m.group(0), True))

    explicit_spans = [(c[0], c[1]) for c in candidates]
    for m in _BARE_NUMBER_RE.finditer(text):
        start, end = m.start(), m.end()
        if _overlaps_any(start, end, excluded) or _overlaps_any(start, end, explicit_spans):
            continue
        num_str = m.group("num")
        has_comma = "," in num_str
        value = round(float(num_str.replace(",", "")), 2)

        # Guard against 4-digit years like 1990 / 2026 when ungrouped.
        if not has_comma and "." not in num_str and len(num_str) == 4 and 1900 <= value <= 2099:
            continue

        bare_ctx = classify_context(
            text,
            start,
            end,
            _BARE_AMOUNT_EXTRA_RULES,
            window=6,
            default="__none__",
        )
        if not has_comma and (bare_ctx == "__none__" or value < 50):
            continue

        candidates.append((start, end, value, m.group(0), False))

    candidates.sort(key=lambda item: item[0])
    results: list[ExtractedAmount] = []
    for start, end, value, raw, has_unit in candidates:
        context = classify_context(
            text,
            start,
            end,
            AMOUNT_CONTEXT_RULES,
            window=6,
            default="unknown",
        )
        results.append(
            ExtractedAmount(
                value=value,
                raw=raw,
                context=context,
                has_currency_or_unit=has_unit,
                start=start,
                end=end,
            )
        )
    return results
