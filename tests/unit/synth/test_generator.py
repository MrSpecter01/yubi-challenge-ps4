"""End-to-end tests for WS1.4 dataset, splits, drift stream, and performance."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from vaudit.contracts.models import CallRecord
from vaudit.synth import generate_dataset
from vaudit.synth.injectors import P0_INJECTORS


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def test_generate_dataset_end_to_end_and_runtime(tmp_path: Path) -> None:
    out1 = tmp_path / "run1"
    out2 = tmp_path / "run2"

    stats1 = generate_dataset(out1, calls=2000, days=7, seed=42, print_stats=True)
    stats2 = generate_dataset(out2, calls=2000, days=7, seed=42, print_stats=False)

    # Runtime SLA: < 15s for demo sizes (2000 stream + 600 dev + 400 heldout + 1500 entities).
    assert stats1.elapsed_s < 15.0

    # Determinism across identical seeds (DB + JSONL splits).
    assert stats1.sources_db_sha256 == stats2.sources_db_sha256
    assert (out1 / "sources.db").read_bytes() == (out2 / "sources.db").read_bytes()
    assert (out1 / "dev" / "calls.jsonl").read_text(encoding="utf-8") == (
        out2 / "dev" / "calls.jsonl"
    ).read_text(encoding="utf-8")
    assert (out1 / "heldout" / "labels.jsonl").read_text(encoding="utf-8") == (
        out2 / "heldout" / "labels.jsonl"
    ).read_text(encoding="utf-8")
    assert (out1 / "stream" / "day_05.jsonl").read_text(encoding="utf-8") == (
        out2 / "stream" / "day_05.jsonl"
    ).read_text(encoding="utf-8")

    # Verify sources.db tables exist and have expected row counts.
    conn = sqlite3.connect(str(out1 / "sources.db"))
    try:
        assert conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 1500
        assert conn.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0] >= 2
    finally:
        conn.close()

    # Verify dev (600, bank_A) and heldout (400, bank_B).
    for split_name, expected_count, expected_bank in (
        ("dev", 600, "bank_A"),
        ("heldout", 400, "bank_B"),
    ):
        calls_rows = _read_jsonl(out1 / split_name / "calls.jsonl")
        label_rows = _read_jsonl(out1 / split_name / "labels.jsonl")
        assert len(calls_rows) == expected_count
        assert len(label_rows) == expected_count
        assert all(lbl["bank"] == expected_bank for lbl in label_rows)

        # Spot-check validation + full P0 coverage in dev & heldout.
        for row in calls_rows[:50]:
            CallRecord.model_validate(row)

        sp = stats1.splits[split_name]
        for pid in P0_INJECTORS:
            assert sp.policy_counts[pid] >= 5, f"Low support for {pid} in {split_name}"

        # Language mix ~50/30/20.
        assert 0.45 <= sp.language_counts["en"] / expected_count <= 0.55
        assert 0.25 <= sp.language_counts["hi-en"] / expected_count <= 0.35
        assert 0.15 <= sp.language_counts["hi"] / expected_count <= 0.25

    # Verify stream (2000 calls across 7 days) + bot 2.3.0 B1 drift from day 5.
    day_files = sorted((out1 / "stream").glob("day_*.jsonl"))
    assert len(day_files) == 7
    stream_calls: list[CallRecord] = []
    for df in day_files:
        for line in df.read_text(encoding="utf-8").splitlines():
            if line:
                stream_calls.append(CallRecord.model_validate_json(line))
    assert len(stream_calls) == 2000

    stream_labels = _read_jsonl(out1 / "stream_labels.jsonl")
    assert len(stream_labels) == 2000
    assert [c.call_id for c in stream_calls] == [r["call_id"] for r in stream_labels]

    # Days 1-4 should have no 2.3.0; days 5-7 should have 2.3.0 with ~30% B1 omission.
    day1_to_4_calls = [
        CallRecord.model_validate_json(line)
        for df in day_files[:4]
        for line in df.read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert all(c.bot_version != "2.3.0" for c in day1_to_4_calls)

    day5_to_7_calls = [
        CallRecord.model_validate_json(line)
        for df in day_files[4:]
        for line in df.read_text(encoding="utf-8").splitlines()
        if line
    ]
    assert any(c.bot_version == "2.3.0" for c in day5_to_7_calls)

    stream_stats = stats1.splits["stream"]
    assert stream_stats.baseline_b1_rate is not None
    assert stream_stats.bot_230_b1_rate is not None
    assert stream_stats.baseline_b1_rate < 0.06
    assert 0.22 <= stream_stats.bot_230_b1_rate <= 0.38
    assert 3 <= stream_stats.out_of_hours_count <= 25
