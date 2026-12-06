"""Shared ±6-token context cue classifier for VAudit data extractors."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Include Devanagari block (\u0900-\u097F) and formatted numbers as single tokens.
_TOKEN_RE = re.compile(r"[\w\u0900-\u097F]+(?:[.,]\d+)*")
_CLAUSE_SEP_RE = re.compile(r"[,.;:!?।]")


@dataclass(frozen=True, slots=True)
class CueRule:
    """Mapping from a normalized context label to lowercase cue phrases."""

    context: str
    phrases: tuple[str, ...]
    priority: int = 0


def tokenize_with_spans(text: str) -> list[tuple[str, int, int]]:
    """Tokenize text into lowercase (token, start, end) tuples."""
    return [(m.group(0).lower(), m.start(), m.end()) for m in _TOKEN_RE.finditer(text)]


def _token_bounds_for_span(
    tokens: list[tuple[str, int, int]],
    span_start: int,
    span_end: int,
) -> tuple[int, int]:
    """Return (first_before_idx_excl, first_after_idx) relative to [span_start, span_end)."""
    before_end = 0
    after_start = len(tokens)
    for idx, (_, t_start, t_end) in enumerate(tokens):
        if t_end <= span_start:
            before_end = idx + 1
        elif t_start >= span_end:
            after_start = idx
            break
    return before_end, after_start


def classify_context(
    text: str,
    span_start: int,
    span_end: int,
    rules: tuple[CueRule, ...],
    *,
    window: int = 6,
    default: str = "unknown",
) -> str:
    """Classify the context of [span_start, span_end) using cue phrases within ±window tokens."""
    tokens = tokenize_with_spans(text)
    if not tokens:
        return default

    before_end, after_start = _token_bounds_for_span(tokens, span_start, span_end)
    left_lo = max(0, before_end - window)
    right_hi = min(len(tokens), after_start + window)

    best_score: tuple[int, int, int, int, int] | None = None
    best_context = default

    # Score both sides independently so a phrase spanning across the match itself is not matched.
    sides: tuple[tuple[int, int, int], ...] = (
        (left_lo, before_end, 0),
        (after_start, right_hi, 1),
    )

    for side_lo, side_hi, is_after in sides:
        if side_lo >= side_hi:
            continue
        side_words = [tokens[i][0] for i in range(side_lo, side_hi)]
        for rule in rules:
            for phrase in rule.phrases:
                p_words = phrase.split()
                p_len = len(p_words)
                if p_len == 0 or p_len > len(side_words):
                    continue
                for offset in range(len(side_words) - p_len + 1):
                    if side_words[offset : offset + p_len] != p_words:
                        continue
                    tok_idx_start = side_lo + offset
                    tok_idx_end = tok_idx_start + p_len - 1
                    if is_after == 0:
                        dist = before_end - tok_idx_end
                        between = text[tokens[tok_idx_end][2] : span_start]
                    else:
                        dist = (tok_idx_start - after_start) + 1
                        between = text[span_end : tokens[tok_idx_start][1]]

                    crosses_clause = 1 if _CLAUSE_SEP_RE.search(between) else 0
                    score = (crosses_clause, dist, -p_len, is_after, -rule.priority)
                    if best_score is None or score < best_score:
                        best_score = score
                        best_context = rule.context

    return best_context
