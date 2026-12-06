"""Unit tests for WS5.4 retries, DLQ, fault injection, and reconciliation."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from vaudit.pipeline.faults import (
    MALFORMED_JSON,
    EnrichmentTimeoutError,
    PermanentError,
    parse_faults,
    retry_async,
)
from vaudit.pipeline.runner import format_reconciliation, run_pipeline_sync
from vaudit.store import AuditStore


def test_parse_faults_validation() -> None:
    cfg = parse_faults("malformed=0.05, enrich_fail=0.1, judge_timeout=0.02, dup=0.25")
    assert cfg.malformed == 0.05
    assert cfg.enrich_fail == 0.1
    assert cfg.judge_timeout == 0.02
    assert cfg.dup == 0.25
    assert cfg.enabled is True

    with pytest.raises(ValueError, match="Unknown fault key"):
        parse_faults("unknown=0.1")
    with pytest.raises(ValueError, match=r"\[0\.0, 1\.0\]"):
        parse_faults("dup=1.5")


def test_retry_async_backoff_and_permanent_fail() -> None:
    async def _run() -> None:
        sleeps: list[float] = []

        async def _fake_sleep(sec: float) -> None:
            sleeps.append(sec)

        attempts = 0

        def _flaky() -> str:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise EnrichmentTimeoutError("timeout")
            return "ok"

        val, used = await retry_async(
            _flaky, max_attempts=3, base_backoff_ms=10.0, sleep_fn=_fake_sleep
        )
        assert val == "ok"
        assert used == 3
        assert sleeps == [0.01, 0.02]

        perm_attempts = 0

        def _perm() -> str:
            nonlocal perm_attempts
            perm_attempts += 1
            raise PermanentError("bad schema")

        with pytest.raises(PermanentError):
            await retry_async(_perm, max_attempts=3, sleep_fn=_fake_sleep)
        assert perm_attempts == 1

    asyncio.run(_run())


def test_pipeline_reconciliation_with_faults_and_dlq(tmp_path: Path) -> None:
    in_dir = tmp_path / "calls"
    in_dir.mkdir()
    golden_dir = Path("data/golden")
    for idx in range(5):
        for g in sorted(golden_dir.glob("G0*.json")):
            raw = g.read_text(encoding="utf-8")
            new_id = f"{g.stem}-COPY-{idx}"
            raw = raw.replace(f'"{g.stem}"', f'"{new_id}"')
            (in_dir / f"{new_id}.json").write_text(raw, encoding="utf-8")
    (in_dir / "sources.json").write_text(
        (golden_dir / "sources.json").read_text(encoding="utf-8"), encoding="utf-8"
    )

    out_dir = tmp_path / "out"
    manifest, _reports = run_pipeline_sync(
        input_path=in_dir,
        out_dir=out_dir,
        workers=4,
        faults="malformed=0.2,enrich_fail=0.15,judge_timeout=0.15,dup=0.2",
        seed=7,
        base_backoff_ms=1.0,
    )

    assert manifest.n_dlq > 0
    assert manifest.n_duplicates_skipped > 0
    assert (
        manifest.n_ingested
        == manifest.n_reports + manifest.n_dlq + manifest.n_duplicates_skipped
    )
    assert "[OK]" in format_reconciliation(manifest)

    with AuditStore(out_dir / "vaudit.db") as store:
        assert store.count_dlq() == manifest.n_dlq
        assert store.count_reports() == manifest.n_reports
        dlq_items = store.list_dlq()
        assert all(item.reason_code == MALFORMED_JSON for item in dlq_items)
