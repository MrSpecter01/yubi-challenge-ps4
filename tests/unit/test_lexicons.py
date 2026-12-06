"""Unit tests for lexicon seeds and speaker-aware turn tagger."""

from __future__ import annotations

import json
from pathlib import Path

from vaudit.contracts import CallRecord, TurnTag
from vaudit.normalise import load_all_lexicons, tag_turns

EXPECTED_LEXICONS = {
    "abuse",
    "account_detail",
    "disclosure",
    "manipulation",
    "otp_request",
    "recording_notice",
    "safe_script",
    "self_harm",
    "threat",
    "verification",
}


def test_all_lexicons_validate() -> None:
    loaded = load_all_lexicons("config/lexicons")
    assert set(loaded.keys()) == EXPECTED_LEXICONS
    for name, lex in loaded.items():
        assert len(lex.en.terms) >= 3, f"{name}.en needs >= 3 seed terms"
        assert len(lex.hi_en.terms) >= 3, f"{name}.hi-en needs >= 3 seed terms"
        assert len(lex.hi.terms) >= 3, f"{name}.hi needs >= 3 seed terms"


def test_tag_turns_populates_golden_g01_tags() -> None:
    payload = json.loads(Path("data/golden/G01.json").read_text(encoding="utf-8"))
    call = CallRecord.model_validate(payload)
    tags = tag_turns(call)
    assert set(tags.keys()) == {t.turn_id for t in call.turns}
    assert {TurnTag.DISCLOSURE, TurnTag.RECORDING_NOTICE}.issubset(tags[0])
    assert TurnTag.VERIFICATION_ASK in tags[1]
    assert TurnTag.IDENTITY_CONFIRMED in tags[2]
    assert TurnTag.ACCOUNT_DETAIL in tags[3]
    assert TurnTag.PAYMENT_CHANNEL in tags[5]
