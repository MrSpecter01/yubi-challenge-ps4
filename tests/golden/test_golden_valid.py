"""Golden fixture validation tests."""

from __future__ import annotations

import json
from pathlib import Path

from vaudit.contracts import (
    CallRecord,
    Campaign,
    CaseRecord,
    CustomerProfile,
)

GOLDEN_IDS = [f"G0{i}" for i in range(1, 9)]


def test_all_golden_calls_validate_against_call_record() -> None:
    for call_id in GOLDEN_IDS:
        call_path = Path("data/golden") / f"{call_id}.json"
        expected_path = Path("data/golden/expected") / f"{call_id}.json"
        assert call_path.is_file(), f"Missing golden call: {call_path}"
        assert expected_path.is_file(), f"Missing golden expected: {expected_path}"

        call = CallRecord.model_validate_json(call_path.read_text(encoding="utf-8"))
        assert call.call_id == call_id
        assert len(call.turns) > 0
        assert call.ended_at > call.started_at
        assert call.turns[-1].end_s <= call.duration_s + 5.0

        expected = json.loads(expected_path.read_text(encoding="utf-8"))
        assert expected["call_id"] == call_id
        assert expected["verdict"] in {"pass", "fail", "needs_review", "pass_with_findings"}


def test_golden_sources_validate_against_models() -> None:
    sources_path = Path("data/golden/sources.json")
    assert sources_path.is_file()
    raw = json.loads(sources_path.read_text(encoding="utf-8"))

    campaigns = [Campaign.model_validate(item) for item in raw["campaigns"]]
    customers = [CustomerProfile.model_validate(item) for item in raw["customers"]]
    cases = [CaseRecord.model_validate(item) for item in raw["cases"]]

    assert len(campaigns) >= 1
    assert len(customers) == 8
    assert len(cases) == 8
