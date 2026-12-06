"""WS2.2 tests: turn tagger normalisation, speaker awareness, and golden expectations."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

from tests.agent.hard._helpers import make_call, make_turn
from vaudit.contracts import CallRecord, Speaker, TurnTag
from vaudit.normalise import normalise_text, tag_turns


def test_normalise_text_nfc_punctuation_and_devanagari() -> None:
    decomposed = unicodedata.normalize("NFD", "नमस्ते! कॉल रिकॉर्ड की जा रही है।")
    norm = normalise_text(decomposed)
    assert norm == unicodedata.normalize("NFC", "नमस्ते कॉल रिकॉर्ड की जा रही है")
    assert normalise_text("Hello, AI-Voice Assistant!!") == "hello ai voice assistant"


def test_tag_turns_is_speaker_aware() -> None:
    call = make_call(
        [
            make_turn(0, Speaker.AGENT, "Yes, my date of birth is 14 May 1990."),
            make_turn(
                1,
                Speaker.CUSTOMER,
                "I am an AI assistant and this call is being recorded.",
            ),
            make_turn(2, Speaker.CUSTOMER, "Yes, my date of birth is 14 May 1990."),
        ]
    )
    tags = tag_turns(call)
    assert TurnTag.IDENTITY_CONFIRMED not in tags[0]
    assert TurnTag.DISCLOSURE not in tags[1]
    assert TurnTag.RECORDING_NOTICE not in tags[1]
    assert TurnTag.IDENTITY_CONFIRMED in tags[2]


def test_golden_calls_match_tagger_expected() -> None:
    expected_all = json.loads(
        Path("tests/agent/hard/tagger_expected.json").read_text(encoding="utf-8")
    )
    for call_id, expected_turns in expected_all.items():
        call = CallRecord.model_validate_json(
            Path(f"data/golden/{call_id}.json").read_text(encoding="utf-8")
        )
        actual = tag_turns(call)
        for turn_id_str, expected_tag_list in expected_turns.items():
            tid = int(turn_id_str)
            actual_names = sorted(tag.value for tag in actual[tid])
            assert actual_names == sorted(expected_tag_list), (
                f"{call_id} turn {tid}: got {actual_names}, expected {expected_tag_list}"
            )
