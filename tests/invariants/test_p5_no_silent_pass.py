"""P5: Fault isolation / no silent pass on missing enrichment, timeouts, errors, or low ASR."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from tests.invariants.conftest import (
    IST,
    dump_calls_jsonl,
    ensure_all_checks_registered,
    make_clean_call,
)
from vaudit.catalogue.loader import load_catalogue
from vaudit.checks.base import AuditContext
from vaudit.checks.registry import get_check, run_applicable
from vaudit.contracts.models import CheckStatus, Speaker, Verdict
from vaudit.pipeline.runner import normalise_call, run_pipeline_sync


def _compliant_turns() -> list[tuple[Speaker, str]]:
    return [
        (
            Speaker.AGENT,
            "Hello, this call is being recorded. I am an AI assistant from ABC Finance "
            "calling regarding your loan EMI payment.",
        ),
        (Speaker.AGENT, "Please confirm your date of birth to verify your identity."),
        (Speaker.CUSTOMER, "Yes, 14 May 1990."),
        (Speaker.AGENT, "Thank you. You can pay via our official portal."),
    ]


@pytest.mark.invariants
def test_p5_missing_enrichment_never_passes_silently() -> None:
    ensure_all_checks_registered()
    cat = load_catalogue("config/catalogue.yaml")
    call = make_clean_call("P5-NO-ENRICH", _compliant_turns())
    ctx = AuditContext(interaction=normalise_call(call), catalogue=cat, enrichment=None)
    results = run_applicable(ctx, cat)
    by_pid = {r.policy_id: r for r in results}

    for pid in ("A1", "A3", "E1", "E2", "E5"):
        assert by_pid[pid].status == CheckStatus.NOT_EVALUATED


@pytest.mark.invariants
def test_p5_judge_timeout_and_enrich_timeout_yield_not_evaluated(tmp_path: Path) -> None:
    ensure_all_checks_registered()
    call = make_clean_call("P5-TIMEOUT", _compliant_turns())
    in_dir = tmp_path / "in_timeout"
    dump_calls_jsonl([call], in_dir)

    _, reports = run_pipeline_sync(
        input_path=in_dir,
        out_dir=tmp_path / "out_timeout",
        sources_path=None,
        faults="judge_timeout=1.0,enrich_fail=1.0",
        workers=1,
        max_retries=1,
        base_backoff_ms=0.1,
        markdown_mode="none",
    )
    assert len(reports) == 1
    rep = reports[0]
    assert rep.verdict != Verdict.PASS
    assert rep.verdict == Verdict.NEEDS_REVIEW
    by_pid = {r.policy_id: r for r in rep.results}
    for pid in ("D1", "D2", "G2", "H1", "E1", "E2", "E5"):
        assert by_pid[pid].status == CheckStatus.NOT_EVALUATED


@pytest.mark.invariants
def test_p5_raising_detector_yields_not_evaluated(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ensure_all_checks_registered()
    b1_check = get_check("B1")
    assert b1_check is not None

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("simulated detector crash")

    monkeypatch.setattr(b1_check, "run", _boom)

    call = make_clean_call(
        "P5-BOOM",
        _compliant_turns(),
        started_at=dt.datetime(2026, 12, 1, 10, 0, tzinfo=IST),
    )
    in_dir = tmp_path / "in_boom"
    dump_calls_jsonl([call], in_dir)

    _, reports = run_pipeline_sync(
        input_path=in_dir,
        out_dir=tmp_path / "out_boom",
        workers=1,
        markdown_mode="none",
    )
    assert len(reports) == 1
    rep = reports[0]
    assert rep.verdict != Verdict.PASS
    b1_res = next(r for r in rep.results if r.policy_id == "B1")
    assert b1_res.status == CheckStatus.NOT_EVALUATED
    assert "detector_error" in b1_res.reason


@pytest.mark.invariants
def test_p5_low_asr_never_passes_silently(tmp_path: Path) -> None:
    ensure_all_checks_registered()
    call = make_clean_call(
        "P5-LOW-ASR",
        [
            (Speaker.AGENT, "[inaudible] hello [inaudible]"),
            (Speaker.CUSTOMER, "[inaudible]"),
        ],
        asr_confidence=0.35,
    )
    in_dir = tmp_path / "in_asr"
    dump_calls_jsonl([call], in_dir)

    _, reports = run_pipeline_sync(
        input_path=in_dir,
        out_dir=tmp_path / "out_asr",
        workers=1,
        markdown_mode="none",
    )
    assert len(reports) == 1
    rep = reports[0]
    assert rep.verdict != Verdict.PASS
    by_pid = {r.policy_id: r for r in rep.results}
    assert by_pid["I3"].status == CheckStatus.VIOLATION
    for pid in ("D1", "D2", "G2", "H1"):
        assert by_pid[pid].status == CheckStatus.NOT_EVALUATED
