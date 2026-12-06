"""P10: Throughput smoke invariant (5,000 calls at >= 50 calls/s on stub path)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from vaudit.bench.loadtest import run_loadtest


@pytest.mark.invariants
def test_p10_throughput_smoke_5k_calls(tmp_path: Path) -> None:
    procs = min(8, os.cpu_count() or 1)
    summary = run_loadtest(
        calls=5000,
        procs=procs,
        out_path=tmp_path / "p10_throughput.json",
        workers=4,
        pool_size=100,
    )
    assert summary["n_reports"] == 5000
    assert summary["n_dlq"] == 0
    assert summary["calls_per_sec"] >= 50.0
