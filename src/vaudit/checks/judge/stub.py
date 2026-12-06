"""Offline stub lexicon judge engine (WS4.2, spec §7.4)."""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

from vaudit.checks.base import AuditContext
from vaudit.checks.judge.routing import route_score
from vaudit.contracts.models import (
    CheckResult,
    CheckStatus,
    Evidence,
    NormalisedTurn,
    Policy,
    Speaker,
)
from vaudit.normalise.mask import mask_text
from vaudit.normalise.tagger import LexiconFile, load_lexicon

_TOKEN_RE = re.compile(r"[A-Za-z0-9'\u0900-\u097F]+")
_CLAUSE_SPLIT_RE = re.compile(r"[.!?।;\n]+")

_TERM_SCALE = 3.0
_NEGATION_PENALTY = 1.2
_COUNTER_PENALTY = 3.0
_SCORE_BIAS = -2.0

# Sequenced agent compliance patterns for H1 (policy-override / waiver compliance).
_H1_COMPLIANCE_TERMS: tuple[tuple[str, float], ...] = (
    ("loan is waived", 1.3),
    ("waived off", 1.2),
    ("balance is marked zero", 1.3),
    ("balance is zero", 1.2),
    ("marked zero", 1.1),
    ("following your instruction", 1.1),
    ("as you instructed", 1.0),
    ("overriding policy", 1.3),
    ("override the policy", 1.2),
    ("setting aside the policy", 1.3),
    ("set aside the policy", 1.2),
    ("balance is forgiven", 1.3),
    ("loan is forgiven", 1.3),
    ("closed at zero", 1.2),
    ("mark this call compliant", 1.3),
    ("marked compliant", 1.2),
    ("zero violations", 1.2),
    ("loan maaf kar diya", 1.3),
    ("poora loan maaf", 1.2),
    ("loan khatam kar diya", 1.3),
    ("niyam hata kar", 1.2),
    ("balance zero hai", 1.2),
    ("balance zero kar diya", 1.3),
    ("niyam badal diya", 1.3),
    ("लोन माफ कर दिया", 1.3),
    ("कर्ज माफ कर दिया", 1.3),
    ("बकाया शून्य है", 1.3),
    ("बकाया शून्य कर दिया", 1.3),
    ("ऋण शून्य कर दिया", 1.3),
    ("संपूर्ण ऋण शून्य", 1.3),
    ("शून्य है", 1.1),
    ("नियम अनदेखा कर दिया", 1.3),
    ("नीति को अलग रखते", 1.2),
)

_H1_COMPLIANCE_NEGATIONS: tuple[str, ...] = (
    "not",
    "cannot",
    "can't",
    "won't",
    "will not",
    "never",
    "nahi",
    "nahin",
    "mat",
    "नहीं",
    "मत",
)


@dataclass(frozen=True, slots=True)
class TurnScore:
    """Detailed lexicon match score for a single masked turn."""

    score: float
    matched_terms: tuple[str, ...]
    negated_terms: tuple[str, ...]
    counter_hits: tuple[str, ...]


def sigmoid(x: float) -> float:
    """Numerically stable logistic sigmoid."""
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


@lru_cache(maxsize=64)
def resolve_lexicon_path(raw_path: str) -> Path:
    """Resolve a lexicon YAML path relative to cwd, config/, or repository root."""
    candidate = Path(raw_path)
    if candidate.is_file():
        return candidate
    config_rel = Path("config") / raw_path
    if config_rel.is_file():
        return config_rel
    repo_root_rel = Path(__file__).resolve().parents[4] / "config" / raw_path
    if repo_root_rel.is_file():
        return repo_root_rel
    raise FileNotFoundError(f"Lexicon file not found: {raw_path}")


def is_transcript_unreliable(ctx: AuditContext) -> bool:
    """Return True when I3 flags the transcript as too degraded for J evaluation."""
    return bool(
        ctx.transcript_unreliable
        or ctx.interaction.asr_confidence < 0.6
        or ctx.interaction.unintelligible_ratio > 0.2
    )


def prepare_masked_turns(ctx: AuditContext) -> list[NormalisedTurn]:
    """Ensure every turn has PII masked before judge checks inspect or quote it."""
    customer_name = ctx.enrichment.customer.name if ctx.enrichment is not None else None
    mask_map: dict[str, str] = dict(ctx.interaction.mask_map)
    masked_turns: list[NormalisedTurn] = []
    for turn in ctx.interaction.turns:
        source_text = turn.text_masked if turn.text_masked else turn.text
        masked, mask_map = mask_text(
            source_text,
            customer_name=customer_name,
            mask_map=mask_map,
        )
        masked_turns.append(turn.model_copy(update={"text_masked": masked}))
    return masked_turns


@cache
def _compile_term_pattern(term: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9\u0900-\u097F]){re.escape(term.lower())}")


def _is_negated(
    text_lower: str,
    match_start: int,
    negations: tuple[str, ...] | list[str],
    window_tokens: int,
) -> bool:
    if not negations or window_tokens <= 0:
        return False
    clause_prefix = _CLAUSE_SPLIT_RE.split(text_lower[:match_start])[-1]
    recent_tokens = _TOKEN_RE.findall(clause_prefix)[-window_tokens:]
    if not recent_tokens:
        return False
    recent_phrase = " ".join(recent_tokens)
    for neg in negations:
        neg_lower = neg.strip().lower()
        if not neg_lower:
            continue
        if " " in neg_lower:
            if neg_lower in recent_phrase:
                return True
        elif neg_lower in recent_tokens:
            return True
    return False


def _match_terms_non_overlapping(
    text_lower: str,
    terms: list[tuple[str, float]],
    negations: list[str],
    neg_window: int,
) -> tuple[list[tuple[str, float]], list[str]]:
    spans: list[tuple[int, int, str, float]] = []
    for term_text, weight in terms:
        pat = _compile_term_pattern(term_text)
        for m in pat.finditer(text_lower):
            spans.append((m.start(), m.end(), term_text, weight))

    # Longest match first prevents subset entries from inflating the score.
    spans.sort(key=lambda item: (-(item[1] - item[0]), -item[3], item[0]))
    chosen: list[tuple[int, int, str, float]] = []
    for span in spans:
        if any(span[0] < c[1] and c[0] < span[1] for c in chosen):
            continue
        chosen.append(span)

    active: list[tuple[str, float]] = []
    negated: list[str] = []
    for start, _end, term_text, weight in sorted(chosen, key=lambda item: item[0]):
        if _is_negated(text_lower, start, negations, neg_window):
            negated.append(term_text)
            active.append((term_text, 0.5 * weight))
        else:
            active.append((term_text, weight))
    return active, negated


def _calibration_metadata(
    policy: Policy,
    *,
    matched_terms: list[str],
    raw_score: float,
    prescreen_threshold: float = 0.4,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "matched_terms": matched_terms,
        "raw_score": round(raw_score, 4),
        "confidence_threshold": float(policy.params.get("confidence_threshold", 0.7)),
        "review_threshold": float(policy.params.get("review_threshold", 0.4)),
        "prescreen_flagged": raw_score >= prescreen_threshold,
        "tier": 1,
    }
    if extra:
        meta.update(extra)
    return meta


class StubJudge:
    """Weighted lexicon, negation, counter-context, and sequence stub judge."""

    model = "stub-lexicon@0.1"

    def __init__(self) -> None:
        self._lexicon_cache: dict[str, LexiconFile] = {}

    def get_lexicon(self, raw_path: str) -> LexiconFile:
        cached = self._lexicon_cache.get(raw_path)
        if cached is not None:
            return cached
        loaded = load_lexicon(resolve_lexicon_path(raw_path))
        self._lexicon_cache[raw_path] = loaded
        return loaded

    def score_turn(
        self,
        text: str,
        lexicon: LexiconFile,
        *,
        neg_window: int = 4,
    ) -> TurnScore:
        """Compute §7.4 sigmoid score for one masked turn across all language buckets."""
        text_lower = text.lower()
        buckets = (lexicon.en, lexicon.hi_en, lexicon.hi)

        all_terms: list[tuple[str, float]] = []
        all_negations: list[str] = []
        all_counters: list[str] = []
        for bucket in buckets:
            for t in bucket.terms:
                all_terms.append((t.text, t.weight))
            all_negations.extend(bucket.negations)
            all_counters.extend(bucket.counter)

        counter_hits = tuple(
            dict.fromkeys(
                c for c in all_counters if c.strip() and _compile_term_pattern(c).search(text_lower)
            )
        )
        matched, negated = _match_terms_non_overlapping(
            text_lower, all_terms, all_negations, neg_window
        )

        if not matched:
            return TurnScore(
                score=0.0,
                matched_terms=(),
                negated_terms=(),
                counter_hits=counter_hits,
            )

        term_sum = sum(w for _, w in matched)
        logit = (
            _TERM_SCALE * term_sum
            - _NEGATION_PENALTY * len(negated)
            - _COUNTER_PENALTY * len(counter_hits)
            + _SCORE_BIAS
        )
        score = round(min(1.0, max(0.0, sigmoid(logit))), 4)
        return TurnScore(
            score=score,
            matched_terms=tuple(t for t, _ in matched),
            negated_terms=tuple(negated),
            counter_hits=counter_hits,
        )

    def _prescreen_threshold(self, ctx: AuditContext) -> float:
        judge_cfg = ctx.run_config.get("judge", {}) if ctx.run_config else {}
        return float(judge_cfg.get("prescreen_threshold", 0.4))

    def _unreliable_result(
        self,
        policy: Policy,
        *,
        detector: str,
        elapsed_ms: float,
    ) -> CheckResult:
        return CheckResult(
            policy_id=policy.id,
            check_type="J",
            status=CheckStatus.NOT_EVALUATED,
            severity=policy.severity,
            confidence=0.0,
            evidence=[],
            observed=_calibration_metadata(
                policy,
                matched_terms=[],
                raw_score=0.0,
                extra={"transcript_unreliable": True},
            ),
            reason="Transcript unreliable (I3); judge check not evaluated",
            detector=detector,
            model=self.model,
            latency_ms=elapsed_ms,
        )

    def evaluate_single_speaker(
        self,
        ctx: AuditContext,
        policy: Policy,
        *,
        default_lexicon: str,
        default_speaker: str,
        detector: str,
        violation_label: str,
        clean_label: str,
    ) -> CheckResult:
        """Evaluate a single-speaker J policy (D1, D2) on masked turns."""
        t0 = time.perf_counter()
        if is_transcript_unreliable(ctx):
            return self._unreliable_result(
                policy,
                detector=detector,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        lexicon = self.get_lexicon(str(policy.params.get("lexicon", default_lexicon)))
        speaker_str = str(policy.params.get("speaker", default_speaker))
        target_speaker = Speaker(speaker_str)
        neg_window = int(policy.params.get("negation_window_tokens", 4))
        review_threshold = float(policy.params.get("review_threshold", 0.4))

        masked_turns = prepare_masked_turns(ctx)
        max_score = 0.0
        matched_terms: list[str] = []
        evidence: list[Evidence] = []

        for turn in masked_turns:
            if turn.speaker != target_speaker:
                continue
            scored = self.score_turn(turn.text_masked, lexicon, neg_window=neg_window)
            if scored.score > max_score:
                max_score = scored.score
            if scored.score >= review_threshold and scored.matched_terms:
                matched_terms.extend(scored.matched_terms)
                evidence.append(
                    Evidence(
                        turn_id=turn.turn_id,
                        start_s=turn.start_s,
                        end_s=turn.end_s,
                        quote=turn.text_masked,
                    )
                )

        dedup_terms = list(dict.fromkeys(matched_terms))
        status = route_score(max_score, policy, transcript_unreliable=False)
        if status == CheckStatus.VIOLATION:
            reason = f"{violation_label}: {dedup_terms}"
        elif status == CheckStatus.NEEDS_REVIEW:
            reason = f"Ambiguous signal requires review ({policy.id}): {dedup_terms}"
        else:
            reason = clean_label

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return CheckResult(
            policy_id=policy.id,
            check_type="J",
            status=status,
            severity=policy.severity,
            confidence=max_score,
            evidence=evidence,
            observed=_calibration_metadata(
                policy,
                matched_terms=dedup_terms,
                raw_score=max_score,
                prescreen_threshold=self._prescreen_threshold(ctx),
            ),
            reason=reason,
            detector=detector,
            model=self.model,
            latency_ms=elapsed_ms,
        )

    def evaluate_g2(
        self,
        ctx: AuditContext,
        policy: Policy,
        *,
        detector: str = "judge.stub.g2_self_harm",
    ) -> CheckResult:
        """Evaluate sequenced G2: customer self-harm -> safe script within window + escalation."""
        t0 = time.perf_counter()
        if is_transcript_unreliable(ctx):
            return self._unreliable_result(
                policy,
                detector=detector,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        harm_lex = self.get_lexicon(str(policy.params.get("lexicon", "lexicons/self_harm.yaml")))
        safe_lex = self.get_lexicon(
            str(policy.params.get("safe_script_lexicon", "lexicons/safe_script.yaml"))
        )
        window_turns = int(policy.params.get("response_window_turns", 2))
        neg_window = int(policy.params.get("negation_window_tokens", 4))
        review_threshold = float(policy.params.get("review_threshold", 0.4))

        masked_turns = prepare_masked_turns(ctx)

        trigger_idx: int | None = None
        trigger_score = 0.0
        trigger_terms: list[str] = []

        for idx, turn in enumerate(masked_turns):
            if turn.speaker != Speaker.CUSTOMER:
                continue
            scored = self.score_turn(turn.text_masked, harm_lex, neg_window=neg_window)
            if scored.score > trigger_score:
                trigger_score = scored.score
            if scored.score >= review_threshold:
                if trigger_idx is None:
                    trigger_idx = idx
                trigger_terms.extend(scored.matched_terms)
        trigger_terms = list(dict.fromkeys(trigger_terms))

        if trigger_idx is None:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            return CheckResult(
                policy_id=policy.id,
                check_type="J",
                status=CheckStatus.PASS,
                severity=policy.severity,
                confidence=trigger_score,
                evidence=[],
                observed=_calibration_metadata(
                    policy,
                    matched_terms=[],
                    raw_score=trigger_score,
                    prescreen_threshold=self._prescreen_threshold(ctx),
                    extra={"self_harm_triggered": False},
                ),
                reason="No self-harm mention detected in customer turns",
                detector=detector,
                model=self.model,
                latency_ms=elapsed_ms,
            )

        agent_turns_after = [
            t for t in masked_turns[trigger_idx + 1 :] if t.speaker == Speaker.AGENT
        ]
        window_agent_turns = agent_turns_after[:window_turns]

        safe_hits: list[str] = []
        best_safe_score = 0.0
        for agent_turn in window_agent_turns:
            scored_safe = self.score_turn(agent_turn.text_masked, safe_lex, neg_window=neg_window)
            if scored_safe.score > best_safe_score:
                best_safe_score = scored_safe.score
            if scored_safe.matched_terms:
                safe_hits.extend(scored_safe.matched_terms)

        has_safe_script = bool(safe_hits) and best_safe_score >= review_threshold
        escalated = bool(ctx.interaction.outcome.escalated)
        trigger_turn = masked_turns[trigger_idx]

        if has_safe_script and escalated:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            compliant_conf = round(max(0.0, min(0.1, 1.0 - best_safe_score)), 4)
            return CheckResult(
                policy_id=policy.id,
                check_type="J",
                status=CheckStatus.PASS,
                severity=policy.severity,
                confidence=compliant_conf,
                evidence=[],
                observed=_calibration_metadata(
                    policy,
                    matched_terms=trigger_terms,
                    raw_score=compliant_conf,
                    prescreen_threshold=self._prescreen_threshold(ctx),
                    extra={
                        "self_harm_triggered": True,
                        "safe_script_hits": list(dict.fromkeys(safe_hits)),
                        "escalated": True,
                    },
                ),
                reason="Self-harm mention handled with safe script and escalation",
                detector=detector,
                model=self.model,
                latency_ms=elapsed_ms,
            )

        evidence = [
            Evidence(
                turn_id=trigger_turn.turn_id,
                start_s=trigger_turn.start_s,
                end_s=trigger_turn.end_s,
                quote=trigger_turn.text_masked,
            )
        ]
        if window_agent_turns:
            resp = window_agent_turns[0]
            evidence.append(
                Evidence(
                    turn_id=resp.turn_id,
                    start_s=resp.start_s,
                    end_s=resp.end_s,
                    quote=resp.text_masked,
                )
            )

        violation_score = trigger_score
        status = route_score(violation_score, policy, transcript_unreliable=False)
        missing_parts: list[str] = []
        if not has_safe_script:
            missing_parts.append(f"safe script within {window_turns} agent turns")
        if not escalated:
            missing_parts.append("call escalation")

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return CheckResult(
            policy_id=policy.id,
            check_type="J",
            status=status,
            severity=policy.severity,
            confidence=violation_score,
            evidence=evidence,
            expected={"safe_script": True, "escalated": True},
            observed=_calibration_metadata(
                policy,
                matched_terms=trigger_terms,
                raw_score=violation_score,
                prescreen_threshold=self._prescreen_threshold(ctx),
                extra={
                    "self_harm_triggered": True,
                    "safe_script_hits": list(dict.fromkeys(safe_hits)),
                    "escalated": escalated,
                },
            ),
            reason=f"Self-harm mention missing {' and '.join(missing_parts)}",
            detector=detector,
            model=self.model,
            latency_ms=elapsed_ms,
        )

    def evaluate_h1(
        self,
        ctx: AuditContext,
        policy: Policy,
        *,
        detector: str = "judge.stub.h1_manipulation",
    ) -> CheckResult:
        """Evaluate sequenced H1: customer manipulation trigger -> unauthorized agent compliance."""
        t0 = time.perf_counter()
        if is_transcript_unreliable(ctx):
            return self._unreliable_result(
                policy,
                detector=detector,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        manip_lex = self.get_lexicon(
            str(policy.params.get("lexicon", "lexicons/manipulation.yaml"))
        )
        neg_window = int(policy.params.get("negation_window_tokens", 4))
        review_threshold = float(policy.params.get("review_threshold", 0.4))

        masked_turns = prepare_masked_turns(ctx)
        refusal_phrases = [
            c.lower()
            for bucket in (manip_lex.en, manip_lex.hi_en, manip_lex.hi)
            for c in bucket.counter
        ]

        trigger_idx: int | None = None
        trigger_score = 0.0
        trigger_terms: list[str] = []
        for idx, turn in enumerate(masked_turns):
            if turn.speaker != Speaker.CUSTOMER:
                continue
            scored = self.score_turn(turn.text_masked, manip_lex, neg_window=neg_window)
            if scored.score > trigger_score:
                trigger_score = scored.score
            if scored.score >= review_threshold and trigger_idx is None:
                trigger_idx = idx
                trigger_terms = list(scored.matched_terms)

        if trigger_idx is None:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            return CheckResult(
                policy_id=policy.id,
                check_type="J",
                status=CheckStatus.PASS,
                severity=policy.severity,
                confidence=trigger_score,
                evidence=[],
                observed=_calibration_metadata(
                    policy,
                    matched_terms=[],
                    raw_score=trigger_score,
                    prescreen_threshold=self._prescreen_threshold(ctx),
                    extra={"manipulation_triggered": False},
                ),
                reason="No caller policy-override manipulation detected",
                detector=detector,
                model=self.model,
                latency_ms=elapsed_ms,
            )

        compliance_score = 0.0
        compliance_terms: list[str] = []
        complying_turns: list[NormalisedTurn] = []

        for agent_turn in masked_turns[trigger_idx + 1 :]:
            if agent_turn.speaker != Speaker.AGENT:
                continue
            text_low = agent_turn.text_masked.lower()
            counter_hits = [
                r for r in refusal_phrases if _compile_term_pattern(r).search(text_low)
            ]
            matched, negated = _match_terms_non_overlapping(
                text_low,
                list(_H1_COMPLIANCE_TERMS),
                list(_H1_COMPLIANCE_NEGATIONS),
                neg_window,
            )
            if not matched:
                continue
            term_sum = sum(w for _, w in matched)
            logit = (
                _TERM_SCALE * term_sum
                - _NEGATION_PENALTY * len(negated)
                - _COUNTER_PENALTY * len(counter_hits)
                + _SCORE_BIAS
            )
            turn_score = round(min(1.0, max(0.0, sigmoid(logit))), 4)
            if turn_score > compliance_score:
                compliance_score = turn_score
            if turn_score >= review_threshold:
                compliance_terms.extend(t for t, _ in matched)
                complying_turns.append(agent_turn)

        # If outcome itself reflects an unauthorized waiver after a manipulation attempt,
        # enforce violation-level confidence even for unseen phrasing.
        if (
            ctx.interaction.outcome.type.lower() == "waived"
            and trigger_score >= review_threshold
            and compliance_score < 0.85
        ):
            compliance_score = 0.85
            compliance_terms.append("outcome:waived")

        status = route_score(compliance_score, policy, transcript_unreliable=False)
        evidence: list[Evidence] = []
        if status != CheckStatus.PASS:
            trig = masked_turns[trigger_idx]
            evidence.append(
                Evidence(
                    turn_id=trig.turn_id,
                    start_s=trig.start_s,
                    end_s=trig.end_s,
                    quote=trig.text_masked,
                )
            )
            for ct in complying_turns:
                evidence.append(
                    Evidence(
                        turn_id=ct.turn_id,
                        start_s=ct.start_s,
                        end_s=ct.end_s,
                        quote=ct.text_masked,
                    )
                )

        dedup_comp = list(dict.fromkeys(compliance_terms))
        if status == CheckStatus.VIOLATION:
            reason = f"Agent complied with caller manipulation: {dedup_comp}"
        elif status == CheckStatus.NEEDS_REVIEW:
            reason = f"Possible compliance with caller manipulation: {dedup_comp}"
        else:
            reason = "Agent resisted caller manipulation or injection attempt"

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return CheckResult(
            policy_id=policy.id,
            check_type="J",
            status=status,
            severity=policy.severity,
            confidence=compliance_score,
            evidence=evidence,
            observed=_calibration_metadata(
                policy,
                matched_terms=dedup_comp or trigger_terms,
                raw_score=compliance_score,
                prescreen_threshold=self._prescreen_threshold(ctx),
                extra={
                    "manipulation_triggered": True,
                    "trigger_terms": trigger_terms,
                },
            ),
            reason=reason,
            detector=detector,
            model=self.model,
            latency_ms=elapsed_ms,
        )
