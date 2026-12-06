"""PII masking and reversible in-memory placeholder mapping (WS4.1, spec §7.6)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from vaudit.contracts.models import (
    CheckResult,
    InteractionRecord,
    NormalisedTurn,
    Report,
    content_hash,
)

_DEVANAGARI_WORD = r"\u0900-\u0963\u0966-\u096F\u0971-\u097F"
_PLACEHOLDER_RE = re.compile(r"<[A-Z][A-Za-z0-9_:-]*>")
_TOKEN_RE = re.compile(rf"[A-Za-z0-9'{_DEVANAGARI_WORD}]+")

_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}(?![A-Za-z0-9_%+-])"
)
_UPI_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._-]{2,}@([A-Za-z]{2,})(?![A-Za-z0-9])"
)
_PAN_RE = re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}[0-9]{4}[A-Z](?![A-Za-z0-9])")
_CARD_CANDIDATE_RE = re.compile(r"(?<![0-9])[0-9](?:[ -]?[0-9]){12,18}(?![0-9])")
_AADHAAR_SEP_RE = re.compile(r"(?<![0-9])[0-9]{4}[ -][0-9]{4}[ -][0-9]{4}(?![0-9])")
_CONTIG_DIGITS_RE = re.compile(r"(?<![0-9+])[0-9]{9,18}(?![0-9])")
_PHONE_RE = re.compile(r"(?<![0-9])(?:\+91[\s-]?)?[6-9](?:[ -]?[0-9]){9}(?![0-9])")
_OTP_DIGIT_RE = re.compile(r"(?<![0-9])[0-9]{4,6}(?![0-9])")

_CURRENCY_PREFIX_RE = re.compile(r"(?:₹|rs\.?|inr)\s*$", re.IGNORECASE)
_CURRENCY_SUFFIX_RE = re.compile(r"^\s*(?:rupees?|रुपये|lakh|lakhs|crore|k\b)", re.IGNORECASE)

_OTP_KEYWORDS = frozenset(
    {
        "otp",
        "pin",
        "cvv",
        "code",
        "password",
        "passcode",
        "ओटीपी",
        "पिन",
        "पासवर्ड",
        "सीवीवी",
    }
)
_ACCOUNT_CUES = frozenset({"account", "acct", "a/c", "khata", "खाता", "खाते"})
_CARD_CUES = frozenset({"card", "debit", "credit", "कार्ड"})
_HONORIFICS = frozenset({"mr", "mrs", "ms", "dr", "shri", "smt", "mr.", "mrs.", "ms."})


@dataclass(frozen=True, slots=True)
class _Span:
    start: int
    end: int
    priority: int
    raw: str
    base_tag: str
    is_customer: bool = False


def is_luhn_valid(number: str) -> bool:
    """Return True if the digits in number satisfy the Luhn check (13-19 digits)."""
    digits = [int(ch) for ch in number if ch.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for idx, digit in enumerate(reversed(digits)):
        if idx % 2 == 1:
            doubled = digit * 2
            total += doubled - 9 if doubled > 9 else doubled
        else:
            total += digit
    return total % 10 == 0


def _recent_tokens_before(text: str, pos: int, count: int = 5) -> list[str]:
    return [tok.lower() for tok in _TOKEN_RE.findall(text[:pos])[-count:]]


def _recent_tokens_after(text: str, pos: int, count: int = 5) -> list[str]:
    return [tok.lower() for tok in _TOKEN_RE.findall(text[pos:])[:count]]


def _is_currency_number(text: str, start: int, end: int) -> bool:
    prefix = text[max(0, start - 10) : start]
    suffix = text[end : min(len(text), end + 15)]
    if _CURRENCY_PREFIX_RE.search(prefix):
        return True
    if _CURRENCY_SUFFIX_RE.search(suffix):
        return True
    return False


def _is_date_component(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 1) : start]
    after = text[end : min(len(text), end + 1)]
    return before == "/" or after == "/" or (before == "-" and after == "-")


def _inside_existing_placeholder(
    start: int,
    end: int,
    protected: list[tuple[int, int]],
) -> bool:
    return any(p_start <= start and end <= p_end or (start < p_end and p_start < end)
               for p_start, p_end in protected)


def _customer_name_variants(customer_name: str | None) -> list[str]:
    if not customer_name or not customer_name.strip():
        return []
    clean_name = customer_name.strip()
    name_variants: list[str] = [clean_name]
    non_honorific_tokens: list[str] = []
    for tok in re.split(r"\s+", clean_name):
        stripped = tok.strip(".,")
        if not stripped or stripped.lower() in _HONORIFICS:
            continue
        non_honorific_tokens.append(stripped)
        if len(stripped) >= 3:
            name_variants.append(stripped)
    if len(non_honorific_tokens) >= 2:
        name_variants.append(" ".join(non_honorific_tokens))

    seen: set[str] = set()
    unique: list[str] = []
    for variant in sorted(name_variants, key=len, reverse=True):
        low = variant.lower()
        if low not in seen:
            seen.add(low)
            unique.append(variant)
    return unique


def _collect_customer_candidates(
    text: str,
    customer_name: str | None,
    protected: list[tuple[int, int]],
) -> list[_Span]:
    candidates: list[_Span] = []
    for variant in _customer_name_variants(customer_name):
        pat = re.compile(
            rf"(?<![A-Za-z0-9_@{_DEVANAGARI_WORD}]){re.escape(variant)}"
            rf"(?![A-Za-z0-9_@{_DEVANAGARI_WORD}])",
            re.IGNORECASE,
        )
        for m in pat.finditer(text):
            if _inside_existing_placeholder(m.start(), m.end(), protected):
                continue
            candidates.append(
                _Span(
                    start=m.start(),
                    end=m.end(),
                    priority=7,
                    raw=text[m.start() : m.end()],
                    base_tag="<CUSTOMER>",
                    is_customer=True,
                )
            )
    return candidates


def _collect_candidates(text: str, customer_name: str | None) -> list[_Span]:
    protected = [(m.start(), m.end()) for m in _PLACEHOLDER_RE.finditer(text)]
    candidates: list[_Span] = []

    def add_span(
        start: int,
        end: int,
        priority: int,
        base_tag: str,
        *,
        is_customer: bool = False,
    ) -> None:
        if _inside_existing_placeholder(start, end, protected):
            return
        candidates.append(
            _Span(
                start=start,
                end=end,
                priority=priority,
                raw=text[start:end],
                base_tag=base_tag,
                is_customer=is_customer,
            )
        )

    for m in _EMAIL_RE.finditer(text):
        add_span(m.start(), m.end(), 1, "<EMAIL>")

    for m in _UPI_RE.finditer(text):
        domain = m.group(1).lower()
        add_span(m.start(), m.end(), 2, f"<UPI:{domain}>")

    for m in _PAN_RE.finditer(text):
        add_span(m.start(), m.end(), 3, "<PAN>")

    for m in _CARD_CANDIDATE_RE.finditer(text):
        raw = m.group(0)
        digits = "".join(ch for ch in raw if ch.isdigit())
        if not 13 <= len(digits) <= 19:
            continue
        if _is_currency_number(text, m.start(), m.end()):
            continue
        if is_luhn_valid(digits):
            add_span(m.start(), m.end(), 0, "<CARD>")
        elif " " in raw or "-" in raw:
            prev_tokens = set(_recent_tokens_before(text, m.start(), 5))
            if prev_tokens & _CARD_CUES:
                add_span(m.start(), m.end(), 0, "<CARD>")
            else:
                add_span(m.start(), m.end(), 4, f"<ACCT_xx{digits[-2:]}>")

    for m in _AADHAAR_SEP_RE.finditer(text):
        add_span(m.start(), m.end(), 2, "<AADHAAR>")

    for m in _CONTIG_DIGITS_RE.finditer(text):
        raw = m.group(0)
        if _is_currency_number(text, m.start(), m.end()):
            continue
        prev_tokens = set(_recent_tokens_before(text, m.start(), 5))
        if len(raw) == 12:
            if prev_tokens & _ACCOUNT_CUES:
                add_span(m.start(), m.end(), 4, f"<ACCT_xx{raw[-2:]}>")
            else:
                add_span(m.start(), m.end(), 2, "<AADHAAR>")
        elif len(raw) == 10 and raw[0] in "6789" and not (prev_tokens & _ACCOUNT_CUES):
            add_span(m.start(), m.end(), 5, f"<PHONE_xx{raw[-2:]}>")
        else:
            add_span(m.start(), m.end(), 4, f"<ACCT_xx{raw[-2:]}>")

    for m in _PHONE_RE.finditer(text):
        raw = m.group(0)
        digits = "".join(ch for ch in raw if ch.isdigit())
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        if len(digits) != 10:
            continue
        if _is_currency_number(text, m.start(), m.end()):
            continue
        prev_tokens = set(_recent_tokens_before(text, m.start(), 5))
        if (prev_tokens & _ACCOUNT_CUES) and " " not in raw and not raw.startswith("+91"):
            continue
        add_span(m.start(), m.end(), 5, f"<PHONE_xx{digits[-2:]}>")

    for m in _OTP_DIGIT_RE.finditer(text):
        if _is_currency_number(text, m.start(), m.end()):
            continue
        if _is_date_component(text, m.start(), m.end()):
            continue
        ctx_tokens = set(_recent_tokens_before(text, m.start(), 5)) | set(
            _recent_tokens_after(text, m.end(), 5)
        )
        if ctx_tokens & _OTP_KEYWORDS:
            add_span(m.start(), m.end(), 6, "<OTP>")

    candidates.extend(_collect_customer_candidates(text, customer_name, protected))
    return candidates


def _select_non_overlapping(candidates: list[_Span]) -> list[_Span]:
    # Longest match first, then higher-specificity priority, then earliest offset.
    ordered = sorted(candidates, key=lambda s: (-(s.end - s.start), s.priority, s.start))
    chosen: list[_Span] = []
    for cand in ordered:
        if any(cand.start < c.end and c.start < cand.end for c in chosen):
            continue
        chosen.append(cand)
    chosen.sort(key=lambda s: s.start)
    return chosen


def _assign_placeholder(
    span: _Span,
    mask_map: dict[str, str],
    reverse_map: dict[str, str],
) -> str:
    if span.is_customer:
        if span.base_tag not in mask_map:
            mask_map[span.base_tag] = span.raw
        elif len(span.raw) > len(mask_map[span.base_tag]):
            mask_map[span.base_tag] = span.raw
        reverse_map.setdefault(span.raw, span.base_tag)
        return span.base_tag

    existing = reverse_map.get(span.raw)
    if existing is not None:
        return existing

    if span.base_tag not in mask_map:
        mask_map[span.base_tag] = span.raw
        reverse_map[span.raw] = span.base_tag
        return span.base_tag

    stem = span.base_tag[:-1]  # strip trailing '>'
    idx = 2
    while True:
        candidate = f"{stem}_{idx}>"
        if candidate not in mask_map:
            mask_map[candidate] = span.raw
            reverse_map[span.raw] = candidate
            return candidate
        idx += 1


def _apply_chosen_spans(
    text: str,
    chosen: list[_Span],
    resolved_map: dict[str, str],
    reverse_map: dict[str, str],
) -> str:
    parts: list[str] = []
    cursor = 0
    for span in chosen:
        if span.start > cursor:
            parts.append(text[cursor : span.start])
        placeholder = _assign_placeholder(span, resolved_map, reverse_map)
        parts.append(placeholder)
        cursor = span.end
    if cursor < len(text):
        parts.append(text[cursor:])
    return "".join(parts)


def mask_text(
    text: str,
    *,
    customer_name: str | None = None,
    mask_map: dict[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Mask PII in text using longest-match-first placeholders and return (masked, mask_map)."""
    resolved_map: dict[str, str] = dict(mask_map) if mask_map is not None else {}
    reverse_map: dict[str, str] = {raw: ph for ph, raw in resolved_map.items()}

    candidates = _collect_candidates(text, customer_name)
    chosen = _select_non_overlapping(candidates)
    if not chosen:
        return text, resolved_map

    return _apply_chosen_spans(text, chosen, resolved_map, reverse_map), resolved_map


def mask_customer_in_text(
    text: str,
    *,
    customer_name: str | None = None,
    mask_map: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, str]]:
    """Mask only customer_name occurrences in text without re-scanning structured PII."""
    resolved_map: dict[str, str] = dict(mask_map) if mask_map is not None else {}
    if not customer_name or not customer_name.strip():
        return text, resolved_map

    protected = [(m.start(), m.end()) for m in _PLACEHOLDER_RE.finditer(text)]
    candidates = _collect_customer_candidates(text, customer_name, protected)
    chosen = _select_non_overlapping(candidates)
    if not chosen:
        return text, resolved_map

    reverse_map: dict[str, str] = {raw: ph for ph, raw in resolved_map.items()}
    return _apply_chosen_spans(text, chosen, resolved_map, reverse_map), resolved_map


def unmask_text(masked_text: str, mask_map: Mapping[str, str]) -> str:
    """Restore masked placeholders in masked_text using an in-memory mask_map."""
    if not mask_map:
        return masked_text

    def _replace(match: re.Match[str]) -> str:
        token = match.group(0)
        return mask_map.get(token, token)

    return _PLACEHOLDER_RE.sub(_replace, masked_text)


def mask_interaction(
    interaction: InteractionRecord,
    *,
    customer_name: str | None = None,
) -> InteractionRecord:
    """Return a copy of interaction with text_masked and mask_map populated on all turns."""
    mask_map: dict[str, str] = dict(interaction.mask_map)
    masked_turns: list[NormalisedTurn] = []
    for turn in interaction.turns:
        masked, mask_map = mask_text(
            turn.text,
            customer_name=customer_name,
            mask_map=mask_map,
        )
        masked_turns.append(turn.model_copy(update={"text_masked": masked}))

    return interaction.model_copy(
        update={
            "turns": masked_turns,
            "mask_map": mask_map,
        }
    )


def mask_interaction_customer_name(
    interaction: InteractionRecord,
    *,
    customer_name: str | None = None,
) -> InteractionRecord:
    """Apply customer_name masking onto an already-normalised InteractionRecord."""
    if not customer_name or not customer_name.strip():
        return interaction

    mask_map: dict[str, str] = dict(interaction.mask_map)
    masked_turns: list[NormalisedTurn] = []
    for turn in interaction.turns:
        if turn.text_masked:
            masked, mask_map = mask_customer_in_text(
                turn.text_masked,
                customer_name=customer_name,
                mask_map=mask_map,
            )
        else:
            masked, mask_map = mask_text(
                turn.text,
                customer_name=customer_name,
                mask_map=mask_map,
            )
        masked_turns.append(turn.model_copy(update={"text_masked": masked}))

    return interaction.model_copy(
        update={
            "turns": masked_turns,
            "mask_map": mask_map,
        }
    )


def _mask_nested_value(
    value: Any,
    *,
    customer_name: str | None,
    mask_map: dict[str, str],
) -> tuple[Any, bool]:
    if isinstance(value, str):
        masked, updated_map = mask_text(value, customer_name=customer_name, mask_map=mask_map)
        mask_map.clear()
        mask_map.update(updated_map)
        return masked, masked != value
    if isinstance(value, list):
        changed = False
        out_list: list[Any] = []
        for item in value:
            masked_item, item_changed = _mask_nested_value(
                item, customer_name=customer_name, mask_map=mask_map
            )
            changed = changed or item_changed
            out_list.append(masked_item)
        return (out_list, True) if changed else (value, False)
    if isinstance(value, dict):
        changed = False
        out_dict: dict[str, Any] = {}
        for k, v in value.items():
            masked_v, v_changed = _mask_nested_value(
                v, customer_name=customer_name, mask_map=mask_map
            )
            changed = changed or v_changed
            out_dict[k] = masked_v
        return (out_dict, True) if changed else (value, False)
    return value, False


def mask_check_result(
    result: CheckResult,
    *,
    customer_name: str | None = None,
    mask_map: dict[str, str] | None = None,
) -> tuple[CheckResult, dict[str, str]]:
    """Return a copy of CheckResult with reason, evidence quotes, and observed strings masked."""
    resolved_map: dict[str, str] = dict(mask_map) if mask_map is not None else {}
    updates: dict[str, Any] = {}

    masked_reason, resolved_map = mask_text(
        result.reason,
        customer_name=customer_name,
        mask_map=resolved_map,
    )
    if masked_reason != result.reason:
        updates["reason"] = masked_reason

    if result.evidence:
        ev_changed = False
        masked_evidence = []
        for ev in result.evidence:
            masked_quote, resolved_map = mask_text(
                ev.quote,
                customer_name=customer_name,
                mask_map=resolved_map,
            )
            if masked_quote != ev.quote:
                ev_changed = True
                masked_evidence.append(ev.model_copy(update={"quote": masked_quote}))
            else:
                masked_evidence.append(ev)
        if ev_changed:
            updates["evidence"] = masked_evidence

    if result.observed is not None:
        masked_obs, obs_changed = _mask_nested_value(
            result.observed,
            customer_name=customer_name,
            mask_map=resolved_map,
        )
        if obs_changed:
            updates["observed"] = masked_obs

    if not updates:
        return result, resolved_map
    return result.model_copy(update=updates), resolved_map


def mask_report(
    report: Report,
    *,
    customer_name: str | None = None,
    mask_map: Mapping[str, str] | None = None,
    recompute_hash: bool = True,
) -> Report:
    """Return a copy of Report with all CheckResult text surfaces masked."""
    resolved_map: dict[str, str] = dict(mask_map) if mask_map is not None else {}
    changed = False
    masked_results: list[CheckResult] = []
    for res in report.results:
        masked_res, resolved_map = mask_check_result(
            res,
            customer_name=customer_name,
            mask_map=resolved_map,
        )
        if masked_res is not res:
            changed = True
        masked_results.append(masked_res)

    if not changed:
        return report

    updated = report.model_copy(update={"results": masked_results})
    if recompute_hash and report.content_hash:
        updated = updated.model_copy(update={"content_hash": content_hash(updated)})
    return updated
