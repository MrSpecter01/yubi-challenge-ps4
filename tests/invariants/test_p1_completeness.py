"""P1: Conservation/completeness invariant (set(ingested) == set(reports) + set(dlq))."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.invariants.conftest import ensure_all_checks_registered
from vaudit.pipeline.runner import run_pipeline_sync
from vaudit.store.db import AuditStore


@pytest.mark.invariants
def test_p1_completeness_with_malformed_faults(
    inv_dataset_dir: Path,
    tmp_path: Path,
) -> None:
    ensure_all_checks_registered()
    out_dir = tmp_path / "out_p1"
    manifest, reports = run_pipeline_sync(
        input_path=inv_dataset_dir / "stream",
        out_dir=out_dir,
        sources_path=inv_dataset_dir / "sources.db",
        workers=4,
        faults="malformed=0.05",
        seed=42,
        markdown_mode="none",
    )

    assert manifest.n_ingested == 100
    assert manifest.n_dlq > 0
    accounted = manifest.n_reports + manifest.n_dlq + manifest.n_duplicates_skipped
    assert accounted == manifest.n_ingested

    with AuditStore(out_dir / "vaudit.db") as store:
        assert store.count_reports() == manifest.n_reports
        assert store.count_dlq() == manifest.n_dlq
        dlq_rows = store.list_dlq()

    report_ids = {r.call_id for r in reports}
    dlq_ids = {d.call_id for d in dlq_rows if d.call_id is not None}
    assert len(report_ids) == manifest.n_reports
    assert report_ids.isdisjoint(dlq_ids)
