"""Tests for WS6.1 Rich console summary and WS6.4 static summary + PNG charts."""

from __future__ import annotations

import json
import struct
from pathlib import Path

from rich.console import Console

from vaudit.pipeline.runner import run_pipeline_sync
from vaudit.report import charts as charts_mod
from vaudit.report import render_console_summary, write_static_summary


def _assert_valid_png(path: Path) -> tuple[int, int]:
    assert path.is_file(), f"Missing PNG chart: {path}"
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert b"IHDR" in data[:32]
    assert b"IEND" in data[-16:]
    # IHDR length (4) + tag (4) at offset 8 -> width, height at offset 16..24
    width, height = struct.unpack(">II", data[16:24])
    assert width > 100 and height > 100
    return width, height


def _write_mock_bench(bench_path: Path) -> None:
    bench_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "split": "heldout",
        "s1_j_recall": 0.94,
        "j2_passed": True,
        "calibration": {
            "ece": 0.032,
            "bins": [
                {"bin": "0.8-0.9", "count": 40, "avg_conf": 0.85, "accuracy": 0.87},
                {"bin": "0.9-1.0", "count": 120, "avg_conf": 0.95, "accuracy": 0.96},
            ],
        },
        "per_policy": {
            "A1": {
                "support": 12,
                "tp": 12,
                "fp": 0,
                "fn": 0,
                "precision": 1.0,
                "recall": 1.0,
                "f1": 1.0,
            },
            "B1": {
                "support": 25,
                "tp": 24,
                "fp": 1,
                "fn": 1,
                "precision": 0.96,
                "recall": 0.96,
                "f1": 0.96,
            },
            "D1": {
                "support": 18,
                "tp": 17,
                "fp": 1,
                "fn": 1,
                "precision": 0.944,
                "recall": 0.944,
                "f1": 0.944,
            },
            "E1": {
                "support": 20,
                "tp": 19,
                "fp": 0,
                "fn": 1,
                "precision": 1.0,
                "recall": 0.95,
                "f1": 0.974,
            },
        },
        "language_slices": {
            "en": {"f1": 0.97, "support": 200},
            "hi-en": {"f1": 0.95, "support": 120},
            "hi": {"f1": 0.94, "support": 80},
        },
    }
    bench_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def test_console_summary_and_static_report_with_and_without_bench(
    tmp_path: Path, monkeypatch
) -> None:
    out_dir = tmp_path / "out"
    run_pipeline_sync("data/golden", out_dir=out_dir, workers=2, markdown_mode="none")

    # 1. Console summary without bench.json
    buf_console = Console(record=True, width=120)
    text_no_bench = render_console_summary(out_dir, console=buf_console, print_to_console=True)
    assert "Verdict Mix" in text_no_bench
    assert "ingested 8 = reports 8 + dlq 0" in text_no_bench
    assert "S1 Alerts" in text_no_bench
    assert "Benchmark Headline" not in text_no_bench

    # 2. Static summary without bench.json -> 2 PNG charts
    summary_path = write_static_summary(out_dir)
    assert summary_path == out_dir / "summary.md"
    md_no_bench = summary_path.read_text(encoding="utf-8")
    assert "# VAudit Run Summary" in md_no_bench
    assert "charts/verdict_mix.png" in md_no_bench
    assert "charts/b1_rate_by_bot_version.png" in md_no_bench
    assert "charts/policy_f1.png" not in md_no_bench
    _assert_valid_png(out_dir / "charts" / "verdict_mix.png")
    _assert_valid_png(out_dir / "charts" / "b1_rate_by_bot_version.png")

    # 3. With mock bench.json + forced stdlib PNG fallback -> 3 PNG charts
    _write_mock_bench(out_dir / "bench" / "bench.json")
    monkeypatch.setattr(charts_mod, "_load_matplotlib_pyplot", lambda: None)

    text_with_bench = render_console_summary(out_dir, print_to_console=False)
    assert "Benchmark Headline" in text_with_bench
    assert "s1_j_recall=0.940" in text_with_bench

    summary_path = write_static_summary(out_dir)
    md_with_bench = summary_path.read_text(encoding="utf-8")
    assert "## Benchmark Headline" in md_with_bench
    assert "charts/policy_f1.png" in md_with_bench
    _assert_valid_png(out_dir / "charts" / "verdict_mix.png")
    _assert_valid_png(out_dir / "charts" / "b1_rate_by_bot_version.png")
    _assert_valid_png(out_dir / "charts" / "policy_f1.png")
