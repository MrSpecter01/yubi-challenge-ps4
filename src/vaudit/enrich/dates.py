"""Date extraction and ±6-token context classification for EN, Hinglish, and Hindi."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from vaudit.enrich._context import CueRule, classify_context

_EN_MONTHS: dict[str, int] = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}

_HI_MONTHS: dict[str, int] = {
    "जनवरी": 1,
    "फरवरी": 2,
    "फ़रवरी": 2,
    "मार्च": 3,
    "अप्रैल": 4,
    "मई": 5,
    "जून": 6,
    "जुलाई": 7,
    "अगस्त": 8,
    "सितंबर": 9,
    "सितम्बर": 9,
    "अक्टूबर": 10,
    "अक्तूबर": 10,
    "नवंबर": 11,
    "नवम्बर": 11,
    "दिसंबर": 12,
    "दिसम्बर": 12,
    # Common Hinglish transliterations
    "janvari": 1,
    "farvari": 2,
    "maarch": 3,
    "aprail": 4,
    "joon": 6,
    "julai": 7,
    "agast": 8,
    "sitambar": 9,
    "aktubar": 10,
    "navambar": 11,
    "disambar": 12,
}

_ALL_MONTHS: dict[str, int] = {**_EN_MONTHS, **_HI_MONTHS}
_MONTH_ALTERNATION = "|".join(
    sorted((re.escape(m) for m in _ALL_MONTHS), key=len, reverse=True)
)

# 1) DD/MM/YYYY or DD-MM-YYYY or DD/MM/YY
_DMY_NUMERIC_RE = re.compile(
    r"(?<![.\d/\-])(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})(?![\d/\-]|\.\d)"
)
# 2) ISO YYYY-MM-DD
_ISO_DATE_RE = re.compile(r"(?<![.\d\-])(\d{4})-(\d{1,2})-(\d{1,2})(?![\d\-]|\.\d)")
# 3) Day + Month (+ optional Year): "5 December 2026", "5th Dec", "5 दिसंबर"
_DAY_MONTH_RE = re.compile(
    rf"(?<![\w\u0900-\u097F])(\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of)?\s+"
    rf"({_MONTH_ALTERNATION})(?:,?\s+(\d{{4}}))?(?![\w\u0900-\u097F])",
    re.IGNORECASE,
)
# 4) Month + Day (+ optional Year): "December 5, 2026", "Dec 5th"
_MONTH_DAY_RE = re.compile(
    rf"(?<![\w\u0900-\u097F])({_MONTH_ALTERNATION})\s+"
    rf"(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?(?![\w\u0900-\u097F])",
    re.IGNORECASE,
)

DATE_CONTEXT_RULES: tuple[CueRule, ...] = (
    CueRule(
        context="dob",
        phrases=(
            "date of birth",
            "dob",
            "birth date",
            "janam tithi",
            "janamdin",
            "जन्मतिथि",
            "जन्म तिथि",
        ),
        priority=5,
    ),
    CueRule(
        context="last_payment",
        phrases=(
            "last payment date",
            "last payment",
            "last paid",
            "previous payment",
            "paid on",
            "payment received on",
            "pichhla bhugtan",
            "pichli payment",
            "pichhla payment",
            "पिछला भुगतान",
            "अंतिम भुगतान",
        ),
        priority=4,
    ),
    CueRule(
        context="arrangement",
        phrases=(
            "partial payment",
            "part payment",
            "arrangement",
            "assurance",
            "promise to pay",
            "promise",
            "committed",
            "commitment",
            "will pay",
            "can pay",
            "logged your",
            "noted your",
            "recorded your",
            "vaada",
            "darj ho",
            "note ho",
            "bhar doonga",
            "bhar sakte",
            "आंशिक भुगतान",
            "आश्वासन",
            "वादा",
            "दर्ज",
        ),
        priority=3,
    ),
    CueRule(
        context="due_date",
        phrases=(
            "emi due date",
            "due date",
            "due on",
            "due by",
            "last date",
            "payment due",
            "due",
            "tak bharna",
            "bharna hai",
            "deya tithi",
            "देय तिथि",
            "अंतिम तिथि",
        ),
        priority=2,
    ),
)


@dataclass(frozen=True, slots=True)
class ExtractedDate:
    """Structured representation of a date extracted from transcript text."""

    day: int
    month: int
    year: int | None
    has_year: bool
    value: dt.date | None
    raw: str
    context: str
    start: int
    end: int

    def matches(self, target: dt.date) -> bool:
        """Return True if this extracted date agrees with target."""
        if self.has_year:
            return self.value == target
        return (self.month, self.day) == (target.month, target.day)

    def iso_or_raw(self) -> str:
        """Return ISO date when resolved, otherwise raw text."""
        return self.value.isoformat() if self.value is not None else self.raw


def _safe_date(year: int, month: int, day: int) -> dt.date | None:
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _is_valid_calendar_day_month(day: int, month: int) -> bool:
    # Use leap year 2024 so 29 Feb without explicit year is still accepted as a date pattern.
    return _safe_date(2024, month, day) is not None


def _expand_two_digit_year(yr: int) -> int:
    return 2000 + yr if yr < 70 else 1900 + yr


def extract_dates(
    text: str,
    *,
    default_year: int | None = None,
) -> list[ExtractedDate]:
    """Extract dates and classify each into due_date, last_payment, arrangement, dob, or unknown."""
    candidates: list[tuple[int, int, str, int, int, int | None]] = []

    for m in _ISO_DATE_RE.finditer(text):
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if _safe_date(year, month, day) is not None:
            candidates.append((m.start(), m.end(), m.group(0), day, month, year))

    for m in _DMY_NUMERIC_RE.finditer(text):
        day, month, raw_year = int(m.group(1)), int(m.group(2)), m.group(3)
        year = _expand_two_digit_year(int(raw_year)) if len(raw_year) == 2 else int(raw_year)
        if _safe_date(year, month, day) is not None:
            candidates.append((m.start(), m.end(), m.group(0), day, month, year))

    for m in _DAY_MONTH_RE.finditer(text):
        day = int(m.group(1))
        month = _ALL_MONTHS.get(m.group(2).lower())
        year = int(m.group(3)) if m.group(3) else None
        if month is None:
            continue
        if year is not None:
            if _safe_date(year, month, day) is None:
                continue
        elif not _is_valid_calendar_day_month(day, month):
            continue
        candidates.append((m.start(), m.end(), m.group(0), day, month, year))

    for m in _MONTH_DAY_RE.finditer(text):
        month = _ALL_MONTHS.get(m.group(1).lower())
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else None
        if month is None:
            continue
        if year is not None:
            if _safe_date(year, month, day) is None:
                continue
        elif not _is_valid_calendar_day_month(day, month):
            continue
        candidates.append((m.start(), m.end(), m.group(0), day, month, year))

    # Deduplicate overlapping spans (keep longest match first, then earlier position).
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    accepted: list[tuple[int, int, str, int, int, int | None]] = []
    for cand in candidates:
        c_start, c_end = cand[0], cand[1]
        if any(not (c_end <= a_start or c_start >= a_end) for a_start, a_end, *_ in accepted):
            continue
        accepted.append(cand)

    results: list[ExtractedDate] = []
    for start, end, raw, day, month, year in accepted:
        has_year = year is not None
        resolved_year = year if year is not None else default_year
        resolved = _safe_date(resolved_year, month, day) if resolved_year is not None else None
        context = classify_context(
            text,
            start,
            end,
            DATE_CONTEXT_RULES,
            window=6,
            default="unknown",
        )
        if context == "unknown":
            # Hindi SOV clauses often place commitment verbs ("वादा दर्ज...", "vaada darj...")
            # 7-10 tokens after the date across an intervening "<amount> ke bhugtan" phrase.
            wider = classify_context(
                text,
                start,
                end,
                (DATE_CONTEXT_RULES[2],),
                window=10,
                default="unknown",
            )
            if wider == "arrangement":
                context = "arrangement"
        results.append(
            ExtractedDate(
                day=day,
                month=month,
                year=year,
                has_year=has_year,
                value=resolved,
                raw=raw,
                context=context,
                start=start,
                end=end,
            )
        )
    return results


def find_date_spans(text: str) -> list[tuple[int, int]]:
    """Return character spans of all dates in text (used to prevent numeric near-misses)."""
    return [(d.start, d.end) for d in extract_dates(text)]
