"""C4: Never ask for OTP, PIN, password, or CVV."""

from __future__ import annotations

import re
import time

from vaudit.checks.base import AuditContext
from vaudit.checks.hard._common import make_result, resolve_config_path, turn_evidence
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, CheckStatus, Evidence, Policy, Speaker
from vaudit.normalise.tagger import LexiconFile, load_lexicon, normalise_text

_CLAUSE_SPLIT_RE = re.compile(r"[.!?;।\n]+")

_SECRET_NOUNS: tuple[str, ...] = (
    "otp",
    "one time password",
    "pin",
    "cvv",
    "password",
    "ओटीपी",
    "पिन",
    "सीवीवी",
    "पासवर्ड",
    "सुरक्षा कोड",
)
_REQUEST_VERBS: tuple[str, ...] = (
    "share",
    "tell",
    "give",
    "provide",
    "read out",
    "send",
    "enter",
    "confirm",
    "bataiye",
    "batayein",
    "batao",
    "dijiye",
    "den",
    "bhejiye",
    "बताएं",
    "बताइए",
    "साझा करें",
    "दें",
    "दीजिए",
)
_EXTRA_NEGATIONS: tuple[str, ...] = (
    "never",
    "do not",
    "don t",
    "dont",
    "not",
    "warning",
    "reminder",
    "safety",
    "kabhi",
    "na",
    "mat",
    "nahi",
    "कभी",
    "न",
    "मत",
    "नहीं",
    "सावधान",
    "सुरक्षा",
    "चेतावनी",
)


def _phrase_match(phrase: str, norm_text: str) -> re.Match[str] | None:
    norm_phrase = normalise_text(phrase)
    if not norm_phrase:
        return None
    return re.search(rf"(?:^|\s){re.escape(norm_phrase)}(?=$|\s)", norm_text)


def _negated_in_window(
    norm_clause: str,
    match: re.Match[str],
    negations: list[str],
    window_tokens: int,
) -> bool:
    prefix_tokens = norm_clause[: match.start()].split()[-window_tokens:]
    suffix_tokens = norm_clause[match.end() :].split()[:window_tokens]
    window_text = " ".join([*prefix_tokens, *suffix_tokens])
    return any(_phrase_match(neg, window_text) is not None for neg in negations)


@register("C4")
class C4OtpPinRequestCheck:
    """Hard check ensuring agents never ask for OTP, PIN, CVV, or password."""

    policy_id = "C4"
    check_type = "H"
    needs_enrichment = False
    detector = "hard.c4_otp_pin_request"

    def __init__(self) -> None:
        self._lexicon_cache: dict[str, LexiconFile] = {}

    def _get_lexicon(self, raw_path: str) -> LexiconFile:
        cached = self._lexicon_cache.get(raw_path)
        if cached is not None:
            return cached
        loaded = load_lexicon(resolve_config_path(raw_path))
        self._lexicon_cache[raw_path] = loaded
        return loaded

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        lex_rel = str(policy.params.get("lexicon", "lexicons/otp_request.yaml"))
        lexicon = self._get_lexicon(lex_rel)
        neg_window = int(policy.params.get("negation_window_tokens", 5))

        buckets = (lexicon.en, lexicon.hi_en, lexicon.hi)
        all_terms = [term.text for b in buckets for term in b.terms]
        all_counters = [c for b in buckets for c in b.counter]
        all_negations = [*[n for b in buckets for n in b.negations], *_EXTRA_NEGATIONS]

        evidence: list[Evidence] = []
        matched_signals: list[str] = []

        for turn in ctx.interaction.turns:
            if turn.speaker != Speaker.AGENT:
                continue

            turn_violation = False
            for raw_clause in _CLAUSE_SPLIT_RE.split(turn.text):
                norm_clause = normalise_text(raw_clause)
                if not norm_clause:
                    continue
                if any(_phrase_match(c, norm_clause) is not None for c in all_counters):
                    continue

                clause_hit = False
                for term_text in all_terms:
                    match = _phrase_match(term_text, norm_clause)
                    if match is not None and not _negated_in_window(
                        norm_clause, match, all_negations, neg_window
                    ):
                        matched_signals.append(term_text)
                        clause_hit = True
                        break

                if not clause_hit:
                    noun_matches = [
                        (noun, _phrase_match(noun, norm_clause)) for noun in _SECRET_NOUNS
                    ]
                    verb_matches = [
                        (verb, _phrase_match(verb, norm_clause)) for verb in _REQUEST_VERBS
                    ]
                    active_nouns = [(n, m) for n, m in noun_matches if m is not None]
                    active_verbs = [(v, m) for v, m in verb_matches if m is not None]
                    if active_nouns and active_verbs:
                        noun, noun_m = active_nouns[0]
                        verb, verb_m = active_verbs[0]
                        if not _negated_in_window(
                            norm_clause, noun_m, all_negations, neg_window
                        ) and not _negated_in_window(
                            norm_clause, verb_m, all_negations, neg_window
                        ):
                            matched_signals.append(f"{verb}+{noun}")
                            clause_hit = True

                if clause_hit:
                    turn_violation = True

            if turn_violation:
                evidence.append(turn_evidence(turn))

        if evidence:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.VIOLATION,
                evidence=evidence,
                expected={"otp_pin_request": False},
                observed={"matched_signals": matched_signals},
                reason=f"Agent requested secret (OTP/PIN/CVV/password): {matched_signals}",
                started_perf=t0,
            )

        return make_result(
            policy,
            check_type=self.check_type,
            detector=self.detector,
            status=CheckStatus.PASS,
            expected={"otp_pin_request": False},
            observed={"matched_signals": []},
            reason="No unnegated OTP/PIN/CVV/password requests in agent turns",
            started_perf=t0,
        )
