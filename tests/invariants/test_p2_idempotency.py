"""P2: Idempotency invariant (duplicate_same and duplicate_conflict)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.invariants.conftest import ensure_all_checks_registered, write_call_subset
from vaudit.pipeline.runner import run_pipeline_sync
from vaudit.store.db import AuditStore


@pytest.mark.invariants
def test_p2_idempotency_same_and_conflict(
    inv_dataset_dir: Path,
    tmp_path: Path,
) -> None:
    ensure_all_checks_registered()
    in_dir = tmp_path / "in_p2"
    write_call_subset(inv_dataset_dir / "stream", in_dir, limit=25)
    out_dir = tmp_path / "out_p2"

    m1, r1 = run_pipeline_sync(
        input_path=in_dir,
        out_dir=out_dir,
        sources_path=inv_dataset_dir / "sources.db",
        workers=4,
        markdown_mode="none",
    )
    assert m1.n_reports == 25
    assert m1.n_duplicates_skipped == 0
    hashes_first = {r.call_id: r.content_hash for r in r1}

    # Replay exact same calls into the same output DB -> all skipped as duplicate_same.
    m2, r2 = run_pipeline_sync(
        input_path=in_dir,
        out_dir=out_dir,
        sources_path=inv_dataset_dir / "sources.db",
        workers=4,
        markdown_mode="none",
    )
    assert m2.n_ingested == 25
    assert m2.n_reports == 0
    assert m2.n_duplicates_skipped == 25
    assert m2.n_dlq == 0
    assert r2 == []

    with AuditStore(out_dir / "vaudit.db") as store:
        assert store.count_reports() == 25
        persisted = {r.call_id: r.content_hash for r in store.list_reports(limit=100)}
        assert persisted == hashes_first

        # Also test duplicate_conflict by altering a call's turns while keeping call_id.
        first_line = (in_dir / "calls.jsonl").read_text(encoding="utf-8").splitlines()[0]
        payload = json.loads(first_line)
        payload["turns"][0]["text"] = "Modified conflicting payload for idempotency check."
        conflict_dir = tmp_path / "in_conflict"
        conflict_dir.mkdir()
        (conflict_dir / "calls.jsonl").write_text(json.dumps(payload) + "\n", encoding="utf-8")

    # Verify AuditStore detects duplicate_conflict when content_hash differs.
    from vaudit.catalogue.loader import load_catalogue
    from vaudit.contracts.models import CallRecord, JudgeInfo
    from vaudit.pipeline.runner import normalise_call
    from vaudit.pipeline.verdict import build_report

    modified_call = CallRecord.model_validate(payload)
    cat = load_catalogue("config/catalogue.yaml")
    conflict_report = build_report(
        normalise_call(modified_call),
        cat,
        [],
        judge_info=JudgeInfo(provider="stub", model="stub-lexicon@0.1"),
    )
    with AuditStore(out_dir / "vaudit.db") as store:
        status = store.insert_report(conflict_report)
        assert status == "duplicate_conflict"
        assert store.count_reports() == 25
