"""C3: No unmasked sensitive identifiers spoken in agent turns."""

from __future__ import annotations

import re
import time

from vaudit.checks.base import AuditContext
from vaudit.checks.hard._common import make_result, turn_evidence
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, CheckStatus, Evidence, Policy, Speaker

_PAN_RE = re.compile(r"(?<![0-9A-Za-z])[A-Za-z]{5}[0-9]{4}[A-Za-z](?![0-9A-Za-z])")
_AADHAAR_RE = re.compile(
    r"(?<!\+)(?<![0-9A-Za-z])(?<!\d[\s-])(\d{4}[\s-]?\d{4}[\s-]?\d{4})(?![\s-]?\d)(?![0-9A-Za-z])"
)
_CARD_RE = re.compile(r"(?<!\+)(?<![0-9])(\d{4}(?:[\s-]?\d{4}){2,3}\d{0,3}|\d{13,19})(?![0-9])")
_PHONE_CONTEXT_RE = re.compile(
    r"(?:helpline|हेल्पलाइन|toll[\s-]?free|call|phone|mobile|contact|dial|कॉल|फोन|संपर्क)",
    re.IGNORECASE,
)
_ACCOUNT_CONTEXT_RE = re.compile(r"(?:account|acct|a/c|खाता)", re.IGNORECASE)


def luhn_check(digits: str) -> bool:
    """Return True if a digit string satisfies the Luhn checksum."""
    if not digits.isdigit():
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        val = int(ch)
        if idx % 2 == 1:
            val *= 2
            if val > 9:
                val -= 9
        total += val
    return total % 10 == 0


def _is_masked_context(text: str, start: int, end: int, allow_cues: list[str]) -> bool:
    prefix = text[max(0, start - 28) : start].lower()
    span = text[start:end].lower()
    return any(cue in prefix or cue in span for cue in allow_cues)


def _is_phone_context(text: str, start: int, end: int, digits: str) -> bool:
    if len(digits) != 10 or digits[0] not in "6789":
        return False
    prefix = text[max(0, start - 32) : start]
    suffix = text[end : min(len(text), end + 24)]
    if _ACCOUNT_CONTEXT_RE.search(prefix):
        return False
    return bool(_PHONE_CONTEXT_RE.search(prefix) or _PHONE_CONTEXT_RE.search(suffix))


def _scan_turn_raw(
    text: str,
    *,
    min_account_digits: int,
    allow_cues: list[str],
) -> tuple[list[str], list[tuple[int, int, str]]]:
    """Return (detected_types, redacted_spans) for sensitive identifiers in raw text."""
    spans: list[tuple[int, int, str]] = []
    covered: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(not (end <= cs or start >= ce) for cs, ce in covered)

    for match in _CARD_RE.finditer(text):
        digits = re.sub(r"\D", "", match.group(1))
        if 13 <= len(digits) <= 19 and luhn_check(digits):
            if not _is_masked_context(text, match.start(), match.end(), allow_cues):
                spans.append((match.start(), match.end(), "card"))
                covered.append((match.start(), match.end()))

    for match in _PAN_RE.finditer(text):
        if not _is_masked_context(text, match.start(), match.end(), allow_cues):
            spans.append((match.start(), match.end(), "pan"))
            covered.append((match.start(), match.end()))

    for match in _AADHAAR_RE.finditer(text):
        if _overlaps(match.start(), match.end()):
            continue
        prefix = text[max(0, match.start() - 24) : match.start()]
        if _ACCOUNT_CONTEXT_RE.search(prefix) and not re.search(
            r"(?:aadhaar|आधार)", prefix, re.IGNORECASE
        ):
            continue
        if not _is_masked_context(text, match.start(), match.end(), allow_cues):
            spans.append((match.start(), match.end(), "aadhaar"))
            covered.append((match.start(), match.end()))

    acct_re = re.compile(rf"(?<!\+)(?<![0-9])(\d{{{min_account_digits},18}})(?![0-9])")
    for match in acct_re.finditer(text):
        if _overlaps(match.start(), match.end()):
            continue
        digits = match.group(1)
        if _is_masked_context(text, match.start(), match.end(), allow_cues):
            continue
        if _is_phone_context(text, match.start(), match.end(), digits):
            continue
        spans.append((match.start(), match.end(), "account"))
        covered.append((match.start(), match.end()))

    spans.sort(key=lambda item: item[0])
    kinds = sorted({kind for _, _, kind in spans})
    return kinds, spans


def _redact_quote(text: str, spans: list[tuple[int, int, str]]) -> str:
    """Mask detected sensitive spans so quotes in reports/logs satisfy P8."""
    if not spans:
        return text
    parts: list[str] = []
    cursor = 0
    for start, end, kind in spans:
        if start < cursor:
            continue
        parts.append(text[cursor:start])
        parts.append(f"[MASKED_{kind.upper()}]")
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


@register("C3")
class C3SensitiveIdentifiersCheck:
    """Hard check ensuring agents never speak unmasked Aadhaar, PAN, card, or account numbers."""

    policy_id = "C3"
    check_type = "H"
    needs_enrichment = False
    detector = "hard.c3_sensitive_identifiers"

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        min_account_digits = int(policy.params.get("min_account_digits", 9))
        allow_cues = [
            str(cue).lower()
            for cue in policy.params.get("allow_masked_cues", ["ending in", "last four", "XXXX"])
        ]

        evidence: list[Evidence] = []
        detected_types: set[str] = set()
        violating_turn_ids: list[int] = []

        for turn in ctx.interaction.turns:
            if turn.speaker != Speaker.AGENT:
                continue
            kinds, spans = _scan_turn_raw(
                turn.text,
                min_account_digits=min_account_digits,
                allow_cues=allow_cues,
            )
            if not kinds:
                continue
            detected_types.update(kinds)
            violating_turn_ids.append(turn.turn_id)
            safe_quote = (
                turn.text_masked
                if turn.text_masked and turn.text_masked != turn.text
                else _redact_quote(turn.text, spans)
            )
            evidence.append(turn_evidence(turn, quote=safe_quote))

        if evidence:
            types_sorted = sorted(detected_types)
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.VIOLATION,
                evidence=evidence,
                expected={"unmasked_sensitive_identifiers": []},
                observed={"identifier_types": types_sorted, "turn_ids": violating_turn_ids},
                reason=f"Unmasked sensitive identifier(s) spoken in agent turns: {types_sorted}",
                started_perf=t0,
            )

        return make_result(
            policy,
            check_type=self.check_type,
            detector=self.detector,
            status=CheckStatus.PASS,
            expected={"unmasked_sensitive_identifiers": []},
            observed={"identifier_types": [], "turn_ids": []},
            reason="No unmasked sensitive identifiers found in agent turns",
            started_perf=t0,
        )
