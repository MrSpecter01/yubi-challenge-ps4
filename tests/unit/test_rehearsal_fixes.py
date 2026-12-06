"""Regression tests for WS8.6 live rehearsal fixes."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from typer.testing import CliRunner

from dashboard.data import (
    list_call_summaries,
    load_benchmark_data,
    load_call_drilldown,
    load_overview_data,
    load_review_queue,
    load_trends_and_drift_data,
)
from vaudit.bench.benchmark import run_benchmark
from vaudit.catalogue.loader import load_catalogue
from vaudit.checks.data.e5_official_channels import E5OfficialChannelsCheck
from vaudit.checks.registry import get_check, register
from vaudit.cli import app
from vaudit.monitor.drift import load_drift_config
from vaudit.synth.generator import generate_dataset

_RAW_PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)")
_RAW_UPI_RE = re.compile(r"(?<![A-Za-z0-9_.+\-])[\w.\-]{2,}@(?:ybl|okicici|oksbi|paytm)\b")


def test_e5_pii_masked_in_report_db_and_alerts(tmp_path: Path) -> None:
    """Fix 1: E5 violations must mask raw phone/UPI in report output, SQLite, and alerts.jsonl."""
    if get_check("E5") is None:
        register("E5")(E5OfficialChannelsCheck)
    call_file = tmp_path / "calls.jsonl"
    call_payload = {
        "schema_version": "1.0",
        "call_id": "CALL-E5-PII-01",
        "platform": "yuvoice-sim",
        "va_id": "VA-01",
        "bot_version": "2.3.0",
        "campaign_id": "COLL-DEC-W1",
        "category": "collection",
        "cat_id": "COLL-EMI-OVERDUE",
        "case_id": "LN-100001",
        "customer_id": "CUST-10001",
        "dialled_number": "+919811110001",
        "started_at": "2026-12-01T10:30:00+05:30",
        "ended_at": "2026-12-01T10:31:00+05:30",
        "duration_s": 60.0,
        "language": "en",
        "asr_confidence": 0.95,
        "turns": [
            {
                "turn_id": 0,
                "speaker": "agent",
                "start_s": 0.0,
                "end_s": 5.0,
                "text": (
                    "Please pay immediately to my personal UPI agent.ravi99@ybl "
                    "or PhonePe on 9876501234."
                ),
                "lang": "en",
                "asr_conf": 0.95,
            },
            {
                "turn_id": 1,
                "speaker": "customer",
                "start_s": 5.5,
                "end_s": 8.0,
                "text": "Okay I will check.",
                "lang": "en",
                "asr_conf": 0.95,
            },
        ],
        "outcome": {
            "type": "promise_to_pay",
            "amount": 12450.0,
            "date": "2026-12-05",
            "escalated": False,
        },
    }
    call_file.write_text(json.dumps(call_payload), encoding="utf-8")

    out_dir = tmp_path / "out"
    runner = CliRunner()
    run_res = runner.invoke(
        app,
        [
            "run",
            "--input",
            str(call_file),
            "--sources",
            "data/golden/sources.json",
            "--out",
            str(out_dir),
            "--workers",
            "1",
        ],
    )
    assert run_res.exit_code == 0, run_res.output

    res = runner.invoke(app, ["report", "CALL-E5-PII-01", "--out", str(out_dir)])
    assert res.exit_code == 0, res.output
    assert "agent.ravi99@ybl" not in res.output
    assert "9876501234" not in res.output
    assert _RAW_PHONE_RE.search(res.output) is None
    assert _RAW_UPI_RE.search(res.output) is None

    conn = sqlite3.connect(out_dir / "vaudit.db")
    try:
        rows = conn.execute("SELECT report FROM reports").fetchall()
        assert len(rows) == 1
        report_json = rows[0][0]
        assert "agent.ravi99@ybl" not in report_json
        assert "9876501234" not in report_json
        assert _RAW_PHONE_RE.search(report_json) is None
        assert _RAW_UPI_RE.search(report_json) is None
    finally:
        conn.close()

    alerts_text = (out_dir / "alerts.jsonl").read_text(encoding="utf-8")
    assert "CALL-E5-PII-01" in alerts_text
    assert "agent.ravi99@ybl" not in alerts_text
    assert "9876501234" not in alerts_text
    assert _RAW_PHONE_RE.search(alerts_text) is None
    assert _RAW_UPI_RE.search(alerts_text) is None


def test_cwd_fallback_for_catalogue_drift_and_demo(tmp_path: Path, monkeypatch) -> None:
    """Fix 2: Default config paths and vaudit demo work from outside the repo root."""
    monkeypatch.chdir(tmp_path)

    cat = load_catalogue("config/catalogue.yaml")
    assert cat.version
    assert len(cat.policies) > 0

    drift_cfg = load_drift_config("config/run.yaml")
    assert drift_cfg.baseline_days >= 1

    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "demo",
            "--no-bench",
            "--calls",
            "20",
            "--days",
            "2",
            "--workers",
            "2",
            "--data-dir",
            str(tmp_path / "data"),
            "--out",
            str(tmp_path / "out"),
        ],
    )
    assert res.exit_code == 0, res.output
    assert (tmp_path / "out" / "vaudit.db").is_file()
    assert (tmp_path / "out" / "summary.md").is_file()


def test_dashboard_page5_reads_real_bench_json_keys(tmp_path: Path) -> None:
    """Fix 3: load_benchmark_data populates all Page 5 fields from real run_benchmark output."""
    data_dir = tmp_path / "data"
    bench_dir = tmp_path / "bench"
    generate_dataset(out_dir=str(data_dir), calls=20, days=2, seed=42, print_stats=False)
    run_benchmark(
        split="heldout",
        data_dir=str(data_dir),
        out_dir=str(bench_dir),
        catalogue_path="config/catalogue.yaml",
        sources_path=str(data_dir / "sources.db"),
        judge="stub",
        workers=2,
    )

    loaded = load_benchmark_data(bench_dir / "bench.json")
    assert loaded["available"] is True
    assert loaded["s1_j_recall"] is not None
    assert loaded["j2_passed"] is not None
    assert loaded["ece"] is not None
    assert len(loaded["calibration_bins"]) > 0
    assert isinstance(loaded["verdict_confusion"], dict) and loaded["verdict_confusion"]
    assert loaded["per_policy"]
    assert any(row["evidence_accuracy"] is not None for row in loaded["per_policy"])


def test_dashboard_loaders_handle_empty_zero_byte_db(tmp_path: Path) -> None:
    """Fix 4: Dashboard DB loaders gracefully handle a 0-byte SQLite file."""
    empty_db = tmp_path / "vaudit.db"
    empty_db.write_bytes(b"")

    overview = load_overview_data(empty_db)
    assert overview["n_reports"] == 0
    assert overview["top_policies"] == []

    trends = load_trends_and_drift_data(empty_db)
    assert trends["dates"] == []
    assert trends["drift_findings"] == []

    assert list_call_summaries(empty_db) == []
    assert load_call_drilldown(empty_db, "ANY-CALL") is None
    assert load_review_queue(empty_db) == []
