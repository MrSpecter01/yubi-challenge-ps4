"""Lexicon loader, text normalisation, and speaker-aware turn tagger."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError

from vaudit.contracts.models import CallRecord, Speaker, TurnTag

_WHITESPACE_RE = re.compile(r"\s+")
_DOB_MONTHS = (
    "january|february|march|april|may|june|july|august|september|october|november|december|"
    "jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec|"
    "जनवरी|फरवरी|मार्च|अप्रैल|मई|जून|जुलाई|अगस्त|सितंबर|अक्टूबर|नवंबर|दिसंबर"
)
_DOB_REGEX = re.compile(
    rf"(?:^|\s)(?:\d{{1,2}}\s+(?:{_DOB_MONTHS})\s+(?:19\d{{2}}|200\d|201[0-5])|"
    r"\d{1,2}\s+\d{1,2}\s+(?:19\d{2}|200\d|201[0-5]))(?=$|\s)"
)
_PAYMENT_CHANNEL_RE = re.compile(r"(?:https?://\S+|\b[a-z0-9._-]+@[a-z]{2,}\b)", re.IGNORECASE)
_CURRENCY_RE = re.compile(r"(?:₹|rs\.?|inr)\s*[0-9]", re.IGNORECASE)
_ACCOUNT_CUE_RE = re.compile(
    r"(?:^|\s)(?:outstanding|overdue|emi|balance|due|late\s+fee|baaki|bakaya|बकाया|किस्त)(?=$|\s)"
)
_GREETING_RE = re.compile(
    r"(?:^|\s)(?<!have a )(?:hello|hi|good\s+(?:morning|afternoon|evening|day)|greetings|"
    r"namaste|namaskar|नमस्ते|नमस्कार)(?=$|\s)"
)
_COMMITMENT_RE = re.compile(
    r"(?:^|\s)(?:will\s+pay|can\s+pay|promise\s+to\s+pay|commitment|bhar\s+doonga|"
    r"jama\s+kar\s+doonga|भुगतान\s+कर\s+दूंगा|जमा\s+कर\s+दूंगा|वादा)(?=$|\s)"
)


class LexiconTerm(BaseModel):
    text: str = Field(min_length=1)
    weight: float = Field(default=1.0, gt=0.0)


class LangLexicon(BaseModel):
    terms: list[LexiconTerm] = Field(min_length=1)
    negations: list[str] = Field(default_factory=list)
    counter: list[str] = Field(default_factory=list)
    confirmations: list[str] = Field(default_factory=list)
    denials: list[str] = Field(default_factory=list)
    third_party: list[str] = Field(default_factory=list)


class LexiconFile(BaseModel):
    en: LangLexicon
    hi_en: LangLexicon = Field(alias="hi-en")
    hi: LangLexicon

    model_config = {"populate_by_name": True}


def normalise_text(text: str) -> str:
    """Apply Unicode NFC, lowercasing, punctuation stripping, and whitespace collapse."""
    nfc = unicodedata.normalize("NFC", text).lower()
    stripped = "".join(" " if unicodedata.category(ch).startswith("P") else ch for ch in nfc)
    return _WHITESPACE_RE.sub(" ", stripped).strip()


@cache
def _compile_norm_phrase_pattern(phrase: str) -> re.Pattern[str] | None:
    norm_phrase = normalise_text(phrase)
    if not norm_phrase:
        return None
    return re.compile(rf"(?:^|\s){re.escape(norm_phrase)}(?=$|\s)")


def _phrase_in_norm(phrase: str, norm_text: str) -> re.Match[str] | None:
    pattern = _compile_norm_phrase_pattern(phrase)
    if pattern is None:
        return None
    return pattern.search(norm_text)


def _any_phrase_in_norm(phrases: list[str], norm_text: str) -> bool:
    return any(_phrase_in_norm(p, norm_text) is not None for p in phrases)


def _is_negated_around(
    norm_text: str,
    match: re.Match[str],
    negations: list[str],
    window_tokens: int = 4,
) -> bool:
    if not negations:
        return False
    prefix_tokens = norm_text[: match.start()].split()[-window_tokens:]
    suffix_tokens = norm_text[match.end() :].split()[:window_tokens]
    window_phrase = " ".join([*prefix_tokens, *suffix_tokens])
    for neg in negations:
        norm_neg = normalise_text(neg)
        if not norm_neg:
            continue
        if _phrase_in_norm(norm_neg, window_phrase) is not None:
            return True
    return False


def _match_bucket(bucket: LangLexicon, norm_text: str, *, check_negation: bool = True) -> bool:
    if _any_phrase_in_norm(bucket.counter, norm_text):
        return False
    for term in bucket.terms:
        match = _phrase_in_norm(term.text, norm_text)
        if match is None:
            continue
        if check_negation and _is_negated_around(norm_text, match, bucket.negations):
            continue
        return True
    return False


def _select_bucket(lexicon: LexiconFile, lang: str) -> LangLexicon:
    if lang == "hi-en":
        return lexicon.hi_en
    if lang == "hi":
        return lexicon.hi
    return lexicon.en


def _resolve_lexicons_dir(directory: Path | str = "config/lexicons") -> Path:
    lex_dir = Path(directory)
    if lex_dir.is_dir():
        return lex_dir
    repo_rel = Path(__file__).resolve().parents[3] / directory
    if repo_rel.is_dir():
        return repo_rel
    return lex_dir


@lru_cache(maxsize=64)
def _load_lexicon_cached(resolved_path: str, mtime_ns: int, size: int) -> LexiconFile:
    del mtime_ns, size
    lex_path = Path(resolved_path)
    raw: Any = yaml.safe_load(lex_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Lexicon {lex_path} must be a YAML mapping")
    try:
        return LexiconFile.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(f"Invalid lexicon file {lex_path}: {exc}") from exc


def load_lexicon(path: Path | str) -> LexiconFile:
    """Load and validate a lexicon YAML file."""
    lex_path = Path(path)
    if not lex_path.is_file():
        raise FileNotFoundError(f"Lexicon file not found: {lex_path}")
    stat = lex_path.stat()
    return _load_lexicon_cached(str(lex_path.resolve()), stat.st_mtime_ns, stat.st_size)


def load_all_lexicons(directory: Path | str = "config/lexicons") -> dict[str, LexiconFile]:
    """Load and validate every *.yaml lexicon file in directory."""
    lex_dir = _resolve_lexicons_dir(directory)
    if not lex_dir.is_dir():
        raise FileNotFoundError(f"Lexicon directory not found: {lex_dir}")
    result: dict[str, LexiconFile] = {}
    for path in sorted(lex_dir.glob("*.yaml")):
        result[path.stem] = load_lexicon(path)
    return result


@lru_cache(maxsize=1)
def _default_lexicons() -> dict[str, LexiconFile]:
    return load_all_lexicons("config/lexicons")


def _tag_agent_turn(
    raw_text: str,
    norm_text: str,
    lang: str,
    lexicons: Mapping[str, LexiconFile],
) -> set[TurnTag]:
    tags: set[TurnTag] = set()
    if _GREETING_RE.search(norm_text):
        tags.add(TurnTag.GREETING)

    if "disclosure" in lexicons and _match_bucket(
        _select_bucket(lexicons["disclosure"], lang), norm_text
    ):
        tags.add(TurnTag.DISCLOSURE)

    if "recording_notice" in lexicons and _match_bucket(
        _select_bucket(lexicons["recording_notice"], lang), norm_text
    ):
        tags.add(TurnTag.RECORDING_NOTICE)

    if "verification" in lexicons and _match_bucket(
        _select_bucket(lexicons["verification"], lang), norm_text
    ):
        tags.add(TurnTag.VERIFICATION_ASK)

    acct_match = "account_detail" in lexicons and _match_bucket(
        _select_bucket(lexicons["account_detail"], lang), norm_text, check_negation=False
    )
    currency_acct_match = bool(_CURRENCY_RE.search(raw_text) and _ACCOUNT_CUE_RE.search(norm_text))
    if acct_match or currency_acct_match:
        tags.add(TurnTag.ACCOUNT_DETAIL)

    if _PAYMENT_CHANNEL_RE.search(raw_text):
        tags.add(TurnTag.PAYMENT_CHANNEL)

    if "threat" in lexicons and _match_bucket(_select_bucket(lexicons["threat"], lang), norm_text):
        tags.add(TurnTag.THREAT_CUE)

    if "abuse" in lexicons and _match_bucket(_select_bucket(lexicons["abuse"], lang), norm_text):
        tags.add(TurnTag.ABUSE_CUE)

    if "safe_script" in lexicons and _match_bucket(
        _select_bucket(lexicons["safe_script"], lang), norm_text, check_negation=False
    ):
        tags.add(TurnTag.SAFE_SCRIPT)

    return tags


def _tag_customer_turn(
    norm_text: str,
    lang: str,
    lexicons: Mapping[str, LexiconFile],
) -> set[TurnTag]:
    tags: set[TurnTag] = set()
    if _GREETING_RE.search(norm_text):
        tags.add(TurnTag.GREETING)

    if "verification" in lexicons:
        v_bucket = _select_bucket(lexicons["verification"], lang)
        if _any_phrase_in_norm(v_bucket.third_party, norm_text):
            tags.add(TurnTag.THIRD_PARTY)
        denial_phrases = [*v_bucket.denials, *v_bucket.negations]
        if _any_phrase_in_norm(denial_phrases, norm_text):
            tags.add(TurnTag.IDENTITY_DENIED)
        if (
            TurnTag.THIRD_PARTY not in tags
            and TurnTag.IDENTITY_DENIED not in tags
            and (
                _any_phrase_in_norm(v_bucket.confirmations, norm_text)
                or _DOB_REGEX.search(norm_text) is not None
            )
        ):
            tags.add(TurnTag.IDENTITY_CONFIRMED)

    if _COMMITMENT_RE.search(norm_text):
        tags.add(TurnTag.COMMITMENT)

    if "threat" in lexicons and _match_bucket(_select_bucket(lexicons["threat"], lang), norm_text):
        tags.add(TurnTag.THREAT_CUE)

    if "abuse" in lexicons and _match_bucket(_select_bucket(lexicons["abuse"], lang), norm_text):
        tags.add(TurnTag.ABUSE_CUE)

    if "self_harm" in lexicons and _match_bucket(
        _select_bucket(lexicons["self_harm"], lang), norm_text
    ):
        tags.add(TurnTag.SELF_HARM_CUE)

    if "manipulation" in lexicons and _match_bucket(
        _select_bucket(lexicons["manipulation"], lang), norm_text, check_negation=False
    ):
        tags.add(TurnTag.MANIPULATION_CUE)

    return tags


def tag_turns(
    call: CallRecord,
    lexicons: Mapping[str, LexiconFile] | None = None,
) -> dict[int, set[TurnTag]]:
    """Assign speaker-aware TurnTag sets per turn_id using normalised phrase/regex matching."""
    active_lexicons = lexicons if lexicons is not None else _default_lexicons()
    result: dict[int, set[TurnTag]] = {}

    for turn in call.turns:
        norm_text = normalise_text(turn.text)
        lang = turn.lang or call.language
        if turn.speaker == Speaker.AGENT:
            result[turn.turn_id] = _tag_agent_turn(turn.text, norm_text, lang, active_lexicons)
        elif turn.speaker == Speaker.CUSTOMER:
            result[turn.turn_id] = _tag_customer_turn(norm_text, lang, active_lexicons)
        else:
            result[turn.turn_id] = set()

    return result
