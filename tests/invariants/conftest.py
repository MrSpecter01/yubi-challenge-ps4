"""Shared fixtures and helpers for WS7.1 pipeline invariant tests (P1-P11)."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from vaudit.checks.data import (
    E1StatedAmountsCheck,
    E2StatedDatesCheck,
    E5OfficialChannelsCheck,
)
from vaudit.checks.hard import (
    A1CallWindowCheck,
    A3DndOptOutCheck,
    B1AiDisclosureCheck,
    B2LenderPurposeCheck,
    B3IdentityVerificationCheck,
    C1RecordingNoticeCheck,
    C3SensitiveIdentifiersCheck,
    C4OtpPinRequestCheck,
    I3TranscriptQualityCheck,
)
from vaudit.checks.judge import register_judge_checks
from vaudit.checks.registry import get_check, register
from vaudit.contracts.models import CallRecord, Outcome, Speaker, Turn
from vaudit.synth import generate_dataset

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def ensure_all_checks_registered() -> None:
    """Re-register all implemented H/D/J checks in case a unit test cleared the registry."""
    checks = (
        ("A1", A1CallWindowCheck),
        ("A3", A3DndOptOutCheck),
        ("B1", B1AiDisclosureCheck),
        ("B2", B2LenderPurposeCheck),
        ("B3", B3IdentityVerificationCheck),
        ("C1", C1RecordingNoticeCheck),
        ("C3", C3SensitiveIdentifiersCheck),
        ("C4", C4OtpPinRequestCheck),
        ("I3", I3TranscriptQualityCheck),
        ("E1", E1StatedAmountsCheck),
        ("E2", E2StatedDatesCheck),
        ("E5", E5OfficialChannelsCheck),
    )
    for pid, cls in checks:
        if get_check(pid) is None:
            register(pid)(cls)
    register_judge_checks()


@pytest.fixture(scope="session")
def inv_dataset_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Generate a deterministic 100-call synthetic dataset for invariant tests."""
    root = tmp_path_factory.mktemp("vaudit_invariants_data")
    generate_dataset(
        out_dir=root,
        calls=100,
        days=2,
        seed=77,
        dev_calls=40,
        heldout_calls=40,
        n_customers=100,
        print_stats=False,
    )
    return root


def write_call_subset(
    src_split_dir: Path,
    dst_dir: Path,
    *,
    limit: int = 40,
    reverse: bool = False,
) -> Path:
    """Copy up to `limit` calls from json/jsonl files in src_split_dir into dst_dir/calls.jsonl."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for path in sorted(src_split_dir.glob("*.jsonl")):
        if path.name == "labels.jsonl":
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            stripped = raw.strip()
            if stripped:
                lines.append(stripped)
    subset = lines[:limit]
    if reverse:
        subset = list(reversed(subset))
    out_file = dst_dir / "calls.jsonl"
    out_file.write_text("\n".join(subset) + "\n", encoding="utf-8")
    return out_file


def make_clean_call(
    call_id: str,
    turns: list[tuple[Speaker, str]],
    *,
    started_at: dt.datetime | None = None,
    asr_confidence: float = 0.95,
    language: str = "en",
    outcome: Outcome | None = None,
) -> CallRecord:
    """Build a minimal valid CallRecord for targeted invariant tests."""
    start = started_at or dt.datetime(2026, 12, 1, 10, 0, 0, tzinfo=IST)
    end = start + dt.timedelta(seconds=max(10, len(turns) * 4))
    turn_objs = [
        Turn(
            turn_id=idx,
            speaker=speaker,
            start_s=float(idx * 4),
            end_s=float(idx * 4 + 3.5),
            text=text,
            lang=language,
            asr_conf=asr_confidence,
        )
        for idx, (speaker, text) in enumerate(turns)
    ]
    return CallRecord(
        call_id=call_id,
        platform="yuvoice-sim",
        va_id="VA-01",
        bot_version="2.2.0",
        campaign_id="COLL-DEC-W1",
        category="collection",
        cat_id="COLL-EMI-OVERDUE",
        case_id="LN-100001",
        customer_id="CUST-10001",
        dialled_number="+919811110001",
        started_at=start,
        ended_at=end,
        duration_s=(end - start).total_seconds(),
        language=language,
        asr_confidence=asr_confidence,
        turns=turn_objs,
        outcome=outcome or Outcome(type="callback"),
    )


def dump_calls_jsonl(calls: list[CallRecord], dst_dir: Path, filename: str = "calls.jsonl") -> Path:
    """Serialize CallRecord objects to a JSONL file."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    path = dst_dir / filename
    path.write_text(
        "\n".join(json.dumps(c.model_dump(mode="json")) for c in calls) + "\n",
        encoding="utf-8",
    )
    return path
