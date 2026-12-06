"""Golden E2E verification for the Phase 1 vertical slice (A1, E1, D1)."""

from __future__ import annotations

import json
from pathlib import Path

from vaudit.pipeline.runner import run_vertical_slice

PHASE1_POLICIES = ("A1", "E1", "D1")


def test_vertical_slice_matches_golden_a1_e1_d1(tmp_path: Path) -> None:
    manifest, reports = run_vertical_slice("data/golden", tmp_path)

    assert manifest.n_ingested == 8
    assert manifest.n_reports == 8
    assert manifest.n_duplicates_skipped == 0
    assert len(reports) == 8

    by_call = {r.call_id: r for r in reports}
    for i in range(1, 9):
        call_id = f"G0{i}"
        assert call_id in by_call
        report = by_call[call_id]

        md_path = tmp_path / "reports" / f"{call_id}.md"
        assert md_path.is_file(), f"Missing Markdown report for {call_id}"
        md_text = md_path.read_text(encoding="utf-8")
        assert report.content_hash in md_text

        expected = json.loads(
            (Path("data/golden/expected") / f"{call_id}.json").read_text(encoding="utf-8")
        )
        actual_statuses = {res.policy_id: res.status.value for res in report.results}
        for policy_id in PHASE1_POLICIES:
            assert actual_statuses[policy_id] == expected["policies"][policy_id], (
                f"{call_id} policy {policy_id}: got {actual_statuses[policy_id]}, "
                f"expected {expected['policies'][policy_id]}"
            )
