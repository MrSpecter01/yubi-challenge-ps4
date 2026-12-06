"""Unit/integration tests for `vaudit demo`, `wordcount.py`, and submission docs (WS8)."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from scripts.wordcount import count_words
from scripts.wordcount import main as wordcount_main
from vaudit.cli import app

_REPO_ROOT = Path(__file__).resolve().parents[2]


def test_required_packaging_and_docs_exist() -> None:
    expected = (
        "Dockerfile",
        "README.md",
        "scripts/wordcount.py",
        "SUBMISSION.md",
        "docs/AI_USAGE_LOG.md",
        "docs/DEMO_SCRIPT.md",
    )
    for rel in expected:
        assert (_REPO_ROOT / rel).is_file(), f"Missing required deliverable: {rel}"

    dockerfile_text = (_REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert 'CMD ["vaudit", "demo"]' in dockerfile_text
    assert "FROM python:3.11-slim AS builder" in dockerfile_text

    ai_log_text = (_REPO_ROOT / "docs/AI_USAGE_LOG.md").read_text(encoding="utf-8")
    assert "AI Was Wrong" in ai_log_text
    assert "StubJudge" in ai_log_text


def test_submission_wordcount_within_limit() -> None:
    submission_path = _REPO_ROOT / "SUBMISSION.md"
    assert count_words(submission_path.read_text(encoding="utf-8")) <= 800
    assert wordcount_main([str(submission_path), "--max", "800"]) == 0


def test_wordcount_enforces_limit(tmp_path: Path) -> None:
    sample = tmp_path / "sample.md"
    sample.write_text("one two three four five\n", encoding="utf-8")
    assert wordcount_main([str(sample), "--max", "5"]) == 0
    assert wordcount_main([str(sample), "--max", "4"]) == 1


def test_vaudit_demo_no_bench_cli(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "demo",
            "--data-dir",
            str(data_dir),
            "--out",
            str(out_dir),
            "--calls",
            "40",
            "--days",
            "2",
            "--seed",
            "42",
            "--no-bench",
        ],
    )
    assert result.exit_code == 0, result.output
    assert (data_dir / "sources.db").is_file()
    assert (out_dir / "vaudit.db").is_file()
    assert (out_dir / "summary.md").is_file()
    assert (out_dir / "charts" / "verdict_mix.png").is_file()
    assert "demo complete in" in result.output
