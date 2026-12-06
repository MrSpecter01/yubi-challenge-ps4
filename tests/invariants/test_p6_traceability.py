"""P6: Traceability & I3 unreliable transcript gating invariant."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.invariants.conftest import (
    dump_calls_jsonl,
    ensure_all_checks_registered,
    make_clean_call,
    write_call_subset,
)
from vaudit.contracts.models import CheckResult, CheckStatus, Report, Speaker, Verdict
from vaudit.pipeline.runner import run_pipeline_sync


@pytest.mark.invariants
def test_p6_traceability_schema_evidence_and_i3_gating(
    inv_dataset_dir: Path,
    tmp_path: Path,
) -> None:
    ensure_all_checks_registered()
    in_dir = tmp_path / "in_p6"
    write_call_subset(inv_dataset_dir / "stream", in_dir, limit=30)

    _, reports = run_pipeline_sync(
        input_path=in_dir,
        out_dir=tmp_path / "out_p6",
        sources_path=inv_dataset_dir / "sources.db",
        workers=4,
        markdown_mode="none",
    )
    assert len(reports) == 30

    for rep in reports:
        validated_rep = Report.model_validate(rep.model_dump())
        assert validated_rep.judge.model
        for res in validated_rep.results:
            validated_res = CheckResult.model_validate(res.model_dump())
            if validated_res.status == CheckStatus.VIOLATION:
                assert len(validated_res.evidence) > 0, (
                    f"{rep.call_id} {validated_res.policy_id} VIOLATION missing evidence"
                )
            if validated_res.check_type == "J" and validated_res.status not in {
                CheckStatus.NOT_IMPLEMENTED,
                CheckStatus.NOT_APPLICABLE,
            }:
                assert 0.0 <= validated_res.confidence <= 1.0
                assert validated_res.model is not None

    # Explicit I3 unreliable transcript on clean call -> NEEDS_REVIEW + J NOT_EVALUATED.
    low_asr_call = make_clean_call(
        "P6-I3-UNRELIABLE",
        [
            (
                Speaker.AGENT,
                "Hello, this call is recorded. I am an AI assistant from ABC Finance "
                "regarding your loan EMI.",
            ),
            (Speaker.AGENT, "Please confirm your date of birth to verify your identity."),
            (Speaker.CUSTOMER, "[inaudible] 14 May 1990 [inaudible]"),
        ],
        asr_confidence=0.45,
    )
    in_i3 = tmp_path / "in_p6_i3"
    dump_calls_jsonl([low_asr_call], in_i3)
    _, i3_reports = run_pipeline_sync(
        input_path=in_i3,
        out_dir=tmp_path / "out_p6_i3",
        sources_path=inv_dataset_dir / "sources.db",
        workers=1,
        markdown_mode="none",
    )
    assert len(i3_reports) == 1
    rep_i3 = i3_reports[0]
    by_pid = {r.policy_id: r for r in rep_i3.results}
    assert by_pid["I3"].status == CheckStatus.VIOLATION
    for j_pid in ("D1", "D2", "G2", "H1"):
        assert by_pid[j_pid].status == CheckStatus.NOT_EVALUATED
    assert rep_i3.verdict == Verdict.NEEDS_REVIEW
