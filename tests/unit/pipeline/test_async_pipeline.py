"""Integration tests for WS5.3 & WS5.6 async runtime, determinism, 2000-call SLA, and CLI."""

from __future__ import annotations

import json
import time
from pathlib import Path

from typer.testing import CliRunner

from vaudit.cli import app
from vaudit.pipeline.runner import run_pipeline_sync
from vaudit.store import AuditStore


def _build_2000_call_fixture(target_dir: Path) -> Path:
    golden_dir = Path("data/golden")
    golden_payloads = [
        (g.stem, json.loads(g.read_text(encoding="utf-8")))
        for g in sorted(golden_dir.glob("G0*.json"))
    ]
    jsonl_path = target_dir / "calls_2000.jsonl"
    lines: list[str] = []
    for idx in range(2000):
        stem, payload = golden_payloads[idx % len(golden_payloads)]
        clone = dict(payload)
        clone["call_id"] = f"{stem}-{idx:04d}"
        lines.append(json.dumps(clone))
    jsonl_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (target_dir / "sources.json").write_text(
        (golden_dir / "sources.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    return jsonl_path


def test_2000_calls_sla_and_worker_determinism(tmp_path: Path) -> None:
    in_dir = tmp_path / "input_2000"
    in_dir.mkdir()
    _build_2000_call_fixture(in_dir)

    out_1 = tmp_path / "out_w1"
    t0 = time.perf_counter()
    m1, r1 = run_pipeline_sync(
        input_path=in_dir,
        out_dir=out_1,
        workers=1,
        markdown_mode="none",
    )
    elapsed_1 = time.perf_counter() - t0

    out_8 = tmp_path / "out_w8"
    t1 = time.perf_counter()
    m8, r8 = run_pipeline_sync(
        input_path=in_dir,
        out_dir=out_8,
        workers=8,
        markdown_mode="none",
    )
    elapsed_8 = time.perf_counter() - t1

    assert elapsed_1 < 60.0
    assert elapsed_8 < 60.0
    assert m1.n_ingested == 2000
    assert m1.n_reports == 2000
    assert m8.n_ingested == 2000
    assert m8.n_reports == 2000

    hashes_1 = {rep.call_id: rep.content_hash for rep in r1}
    hashes_8 = {rep.call_id: rep.content_hash for rep in r8}
    assert hashes_1 == hashes_8

    verdicts_1 = {rep.call_id: rep.verdict for rep in r1}
    verdicts_8 = {rep.call_id: rep.verdict for rep in r8}
    assert verdicts_1 == verdicts_8

    with AuditStore(out_1 / "vaudit.db") as s1, AuditStore(out_8 / "vaudit.db") as s8:
        assert s1.count_alerts() == s8.count_alerts()
        assert s1.count_review_queue() == s8.count_review_queue()


def test_cli_generate_and_run_with_sqlite_enrichment(tmp_path: Path) -> None:
    runner = CliRunner()
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"

    res_gen = runner.invoke(
        app,
        ["generate", "--calls", "40", "--days", "3", "--seed", "11", "--out", str(data_dir)],
    )
    assert res_gen.exit_code == 0, res_gen.output
    assert "generated out=" in res_gen.output
    assert (data_dir / "sources.db").is_file()

    res_run = runner.invoke(
        app,
        [
            "run",
            "--input",
            str(data_dir / "stream"),
            "--judge",
            "stub",
            "--workers",
            "4",
            "--faults",
            "malformed=0.05,dup=0.05",
            "--out",
            str(out_dir),
            "--catalogue",
            "config/catalogue.yaml",
        ],
    )
    assert res_run.exit_code == 0, res_run.output
    assert "reconciliation: ingested=" in res_run.output
    assert "[OK]" in res_run.output

    with AuditStore(out_dir / "vaudit.db") as store:
        assert store.count_reports() > 0
        # Verify per-stage timings were persisted on reports
        sample = store.list_reports(limit=1)[0]
        assert "validate_ms" in sample.timings_ms
        assert "normalise_ms" in sample.timings_ms
        assert "enrich_ms" in sample.timings_ms
        assert "hard_ms" in sample.timings_ms
        assert "data_ms" in sample.timings_ms
        assert "judge_ms" in sample.timings_ms
        assert "verdict_ms" in sample.timings_ms
        assert "total_ms" in sample.timings_ms
