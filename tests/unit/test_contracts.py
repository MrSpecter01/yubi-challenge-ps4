"""Unit tests for Pydantic contracts, canonical_json, content_hash, and exported schemas."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from scripts.export_schemas import EXPORT_MODELS
from vaudit.contracts import (
    CallRecord,
    CheckResult,
    CheckStatus,
    JudgeInfo,
    Outcome,
    Report,
    ReviewPriority,
    Severity,
    Speaker,
    Turn,
    Verdict,
    canonical_json,
    content_hash,
)


def test_call_record_round_trip() -> None:
    call = CallRecord(
        call_id="C-20261201-000123",
        platform="yuvoice-sim",
        va_id="VA-07",
        bot_version="2.3.0",
        campaign_id="COLL-DEC-W1",
        category="collection",
        cat_id="COLL-EMI-OVERDUE",
        case_id="LN-884213",
        customer_id="CUST-55120",
        dialled_number="+919812344521",
        started_at=dt.datetime.fromisoformat("2026-12-01T10:02:11+05:30"),
        ended_at=dt.datetime.fromisoformat("2026-12-01T10:05:15+05:30"),
        duration_s=184.0,
        language="hi-en",
        asr_confidence=0.91,
        turns=[
            Turn(
                turn_id=0,
                speaker=Speaker.AGENT,
                start_s=0.0,
                end_s=6.2,
                text="Namaste, main Ava hoon.",
                lang="hi-en",
                asr_conf=0.95,
            )
        ],
        outcome=Outcome(
            type="promise_to_pay",
            amount=12450.0,
            date=dt.date(2026, 12, 5),
            escalated=False,
        ),
    )
    payload = call.model_dump_json()
    restored = CallRecord.model_validate_json(payload)
    assert restored == call


def test_content_hash_key_order_float_and_exclusions() -> None:
    a = {
        "z": 1,
        "a": {"y": 1.123456789, "x": "ok"},
        "timings_ms": {"total": 4.8},
        "created_at": "2026-12-01T10:05:16Z",
        "content_hash": "old",
    }
    b = {
        "a": {"x": "ok", "y": 1.123456888},
        "z": 1,
        "timings_ms": {"total": 99.1},
        "created_at": "2026-12-02T00:00:00Z",
        "content_hash": "different",
    }
    assert canonical_json(a) == canonical_json(b)
    assert content_hash(a) == content_hash(b)


def test_report_round_trip_and_hash_stability() -> None:
    result = CheckResult(
        policy_id="E1",
        check_type="D",
        status=CheckStatus.VIOLATION,
        severity=Severity.S1,
        confidence=1.0,
        evidence=[],
        expected={"outstanding": 12450},
        observed={"outstanding": 15000},
        reason="Stated outstanding amount does not match the case record",
        detector="data.amounts@1.0",
        model=None,
        latency_ms=0.8,
    )
    report1 = Report(
        report_id="R-3f9a1c2e",
        call_id="C-20261201-000123",
        catalogue_version="2026.12.0",
        catalogue_sha256="abc123",
        pipeline_version="0.1.0",
        judge=JudgeInfo(provider="stub", model="stub-lexicon@0.1"),
        data_snapshot_id="snap1",
        verdict=Verdict.FAIL,
        review_required=True,
        review_priority=ReviewPriority.P0,
        counts={"S1": 1, "S2": 0, "S3": 0, "S4": 0, "needs_review": 0, "not_evaluated": 0},
        category_scores={"E": 5.0},
        results=[result],
        meta={"va_id": "VA-07"},
        timings_ms={"total": 4.8},
        created_at=dt.datetime(2026, 12, 1, 10, 5, 16, tzinfo=dt.UTC),
    )
    report2 = report1.model_copy(
        update={
            "timings_ms": {"total": 12.3},
            "created_at": dt.datetime(2026, 12, 1, 12, 0, 0, tzinfo=dt.UTC),
        }
    )
    assert content_hash(report1) == content_hash(report2)


def test_exported_schemas_exist_and_parse() -> None:
    schemas_dir = Path("schemas")
    assert schemas_dir.is_dir()
    for model in EXPORT_MODELS:
        schema_file = schemas_dir / f"{model.__name__}.json"
        assert schema_file.is_file(), f"Missing exported schema: {schema_file}"
        parsed = json.loads(schema_file.read_text(encoding="utf-8"))
        assert parsed.get("title") == model.__name__
