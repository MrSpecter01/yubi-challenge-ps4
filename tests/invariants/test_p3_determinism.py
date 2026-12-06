"""P3: Determinism invariant across worker counts and shuffled input order."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.invariants.conftest import ensure_all_checks_registered, write_call_subset
from vaudit.pipeline.runner import run_pipeline_sync


@pytest.mark.invariants
def test_p3_determinism_workers_and_order(
    inv_dataset_dir: Path,
    tmp_path: Path,
) -> None:
    ensure_all_checks_registered()
    in_fwd = tmp_path / "in_fwd"
    in_rev = tmp_path / "in_rev"
    write_call_subset(inv_dataset_dir / "stream", in_fwd, limit=50, reverse=False)
    write_call_subset(inv_dataset_dir / "stream", in_rev, limit=50, reverse=True)

    _, r_w1 = run_pipeline_sync(
        input_path=in_fwd,
        out_dir=tmp_path / "out_w1",
        sources_path=inv_dataset_dir / "sources.db",
        workers=1,
        markdown_mode="none",
    )
    _, r_w4_rev = run_pipeline_sync(
        input_path=in_rev,
        out_dir=tmp_path / "out_w4_rev",
        sources_path=inv_dataset_dir / "sources.db",
        workers=4,
        markdown_mode="none",
    )

    assert len(r_w1) == 50
    assert len(r_w4_rev) == 50

    by_id_1 = {r.call_id: r for r in r_w1}
    by_id_4 = {r.call_id: r for r in r_w4_rev}
    assert set(by_id_1) == set(by_id_4)

    for call_id in sorted(by_id_1):
        rep1 = by_id_1[call_id]
        rep4 = by_id_4[call_id]
        assert rep1.content_hash == rep4.content_hash
        assert rep1.verdict == rep4.verdict
        hd1 = [
            (res.policy_id, res.status, res.confidence, res.expected, res.observed)
            for res in rep1.results
            if res.check_type in {"H", "D"}
        ]
        hd4 = [
            (res.policy_id, res.status, res.confidence, res.expected, res.observed)
            for res in rep4.results
            if res.check_type in {"H", "D"}
        ]
        assert hd1 == hd4
