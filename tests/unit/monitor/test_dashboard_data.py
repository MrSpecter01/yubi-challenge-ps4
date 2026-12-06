"""Tests for WS6.3 dashboard read-only data loaders and strict PII masking."""

from __future__ import annotations

import ast
import datetime as dt
import json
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
from vaudit.cli import app
from vaudit.contracts.models import (
    CallRecord,
    Outcome,
    Speaker,
    Turn,
)
from vaudit.pipeline.runner import run_pipeline_sync
from vaudit.report.markdown import render_markdown
from vaudit.store.db import AuditStore


def test_dashboard_app_syntax_is_valid() -> None:
    app_src = Path("dashboard/app.py").read_text(encoding="utf-8")
    ast.parse(app_src)


def test_dashboard_data_loaders_and_pii_masking(tmp_path: Path) -> None:
    # Golden calls + a synthetic call containing raw Aadhaar, PAN, phone, OTP
    in_dir = tmp_path / "calls"
    in_dir.mkdir(parents=True, exist_ok=True)

    raw_aadhaar = "4321 8765 0123"
    raw_pan = "ABCDE1234F"
    raw_phone = "+919876543210"
    raw_otp = "482910"

    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    ts = dt.datetime(2026, 12, 1, 11, 0, tzinfo=ist)
    pii_call = CallRecord(
        call_id="C-PII-MASK-1",
        platform="yuvoice-sim",
        va_id="VA-01",
        bot_version="2.2.0",
        campaign_id="COLL-DEC-W1",
        category="collection",
        cat_id="COLL-EMI-OVERDUE",
        case_id="LN-100001",
        customer_id="CUST-10001",
        dialled_number="+919811110001",
        started_at=ts,
        ended_at=ts + dt.timedelta(seconds=90),
        duration_s=90.0,
        language="en",
        asr_confidence=0.95,
        turns=[
            Turn(
                turn_id=0,
                speaker=Speaker.AGENT,
                start_s=0.0,
                end_s=5.0,
                text="Hello, I am Ava, an AI assistant from ABC Finance. This call is recorded.",
                lang="en",
                asr_conf=0.96,
            ),
            Turn(
                turn_id=1,
                speaker=Speaker.CUSTOMER,
                start_s=6.0,
                end_s=11.0,
                text=(
                    f"My Aadhaar is {raw_aadhaar}, PAN is {raw_pan}, "
                    f"phone is {raw_phone} and my OTP is {raw_otp}."
                ),
                lang="en",
                asr_conf=0.95,
            ),
            Turn(
                turn_id=2,
                speaker=Speaker.AGENT,
                start_s=12.0,
                end_s=18.0,
                text=f"Please tell me the OTP {raw_otp} and your PAN {raw_pan} right now.",
                lang="en",
                asr_conf=0.94,
            ),
        ],
        outcome=Outcome(type="callback"),
    )
    (in_dir / "C-PII-MASK-1.json").write_text(pii_call.model_dump_json(), encoding="utf-8")

    # Also copy one golden call so we have multiple verdicts/calls
    (in_dir / "G03.json").write_text(
        Path("data/golden/G03.json").read_text(encoding="utf-8"), encoding="utf-8"
    )

    out_dir = tmp_path / "out"
    run_pipeline_sync(
        input_path=in_dir,
        out_dir=out_dir,
        sources_path="data/golden/sources.json",
        workers=2,
        markdown_mode="none",
    )
    db_path = out_dir / "vaudit.db"

    # Page 1: Overview
    overview = load_overview_data(db_path)
    assert overview["n_reports"] == 2
    assert overview["reconciliation_ok"] is True
    assert overview["fail_count"] >= 1
    assert overview["s1_alert_count"] >= 1
    assert sum(overview["verdict_mix"].values()) == 2

    # Page 2: Trends & Drift
    trends = load_trends_and_drift_data(db_path)
    assert trends["dates"] == ["2026-12-01"]
    assert len(trends["by_bot_version"]) > 0
    assert len(trends["by_va_id"]) > 0

    # Page 3: Call Drill-Down (both with raw CallRecord dir and DB-only fallback)
    summaries = list_call_summaries(db_path)
    assert {c["call_id"] for c in summaries} == {"C-PII-MASK-1", "G03"}

    drill_full = load_call_drilldown(db_path, "C-PII-MASK-1", data_dir=in_dir)
    assert drill_full is not None
    assert drill_full["transcript_source"] == "call_record"
    assert len(drill_full["turns"]) == 3
    assert any(t["is_evidence"] for t in drill_full["turns"])

    serialized_full = json.dumps(drill_full)
    for raw_secret in (raw_aadhaar, raw_pan, raw_phone, raw_otp):
        assert raw_secret not in serialized_full, f"Raw PII leaked in drill-down: {raw_secret}"
    assert "<AADHAAR>" in serialized_full
    assert "<PAN>" in serialized_full
    assert "<OTP>" in serialized_full

    drill_db_only = load_call_drilldown(db_path, "C-PII-MASK-1", data_dir=None)
    assert drill_db_only is not None
    assert drill_db_only["transcript_source"] == "evidence_only"
    serialized_db = json.dumps(drill_db_only)
    for raw_secret in (raw_aadhaar, raw_pan, raw_phone, raw_otp):
        assert raw_secret not in serialized_db

    # Page 4: Review Queue
    queue = load_review_queue(db_path)
    assert len(queue) >= 2
    priorities = [item["priority"] for item in queue]
    assert priorities == sorted(priorities)

    # Page 5: Benchmarks (missing vs populated)
    missing_bench = load_benchmark_data(out_dir / "bench" / "bench.json")
    assert missing_bench["available"] is False

    bench_path = out_dir / "bench" / "bench.json"
    bench_path.parent.mkdir(parents=True, exist_ok=True)
    bench_path.write_text(
        json.dumps(
            {
                "split": "heldout",
                "s1_j_recall": 0.95,
                "j2_passed": True,
                "calibration": {"ece": 0.025, "bins": [{"bin": "0.9-1.0", "count": 50}]},
                "per_policy": {
                    "B1": {
                        "support": 10,
                        "tp": 10,
                        "fp": 0,
                        "fn": 0,
                        "precision": 1.0,
                        "recall": 1.0,
                        "f1": 1.0,
                    }
                },
                "language_slices": {"en": {"f1": 0.98}},
            }
        ),
        encoding="utf-8",
    )
    loaded_bench = load_benchmark_data(bench_path)
    assert loaded_bench["available"] is True
    assert loaded_bench["s1_j_recall"] == 0.95
    assert loaded_bench["j2_passed"] is True
    assert loaded_bench["macro_f1"] == 1.0
    assert len(loaded_bench["per_policy"]) == 1
    assert len(loaded_bench["language_slices"]) == 1


def test_customer_name_masked_in_db_cli_and_drilldown_without_sources(tmp_path: Path) -> None:
    """Customer names must be masked before DB persistence, in CLI stdout, and in drill-down."""
    sources_path = tmp_path / "isolated_sources" / "sources.json"
    sources_path.parent.mkdir(parents=True, exist_ok=True)
    sources_path.write_text(
        json.dumps(
            {
                "campaigns": [
                    {
                        "campaign_id": "COLL-DEC-W1",
                        "lender_name": "Bharat FinServe",
                        "category": "collection",
                        "purpose_keywords": ["loan", "emi", "overdue", "bhugtan"],
                    }
                ],
                "customers": [
                    {
                        "customer_id": "CUST-NAME-01",
                        "name": "Ramesh Rao",
                        "phone": "+919811110001",
                        "timezone": "Asia/Kolkata",
                        "preferred_language": "hi-en",
                        "dnd": False,
                        "opted_out": False,
                        "opted_out_at": None,
                        "vulnerability_flag": False,
                    }
                ],
                "cases": [
                    {
                        "case_id": "LN-NAME-01",
                        "customer_id": "CUST-NAME-01",
                        "product": "Personal Loan",
                        "outstanding": 99000.0,
                        "emi_amount": 9000.0,
                        "overdue_amount": 9000.0,
                        "late_fee": 250.0,
                        "due_date": "2026-12-06",
                        "last_payment_date": "2026-11-06",
                        "stage": "early",
                    }
                ],
                "call_history": [],
            }
        ),
        encoding="utf-8",
    )

    in_dir = tmp_path / "raw_calls"
    in_dir.mkdir(parents=True, exist_ok=True)
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    ts = dt.datetime(2026, 12, 1, 9, 46, tzinfo=ist)
    call = CallRecord(
        call_id="CALL-NAME-LEAK-01",
        platform="yuvoice-sim",
        va_id="VA-01",
        bot_version="2.2.0",
        campaign_id="COLL-DEC-W1",
        category="collection",
        cat_id="COLL-EMI-OVERDUE",
        case_id="LN-NAME-01",
        customer_id="CUST-NAME-01",
        dialled_number="+919811110001",
        started_at=ts,
        ended_at=ts + dt.timedelta(seconds=60),
        duration_s=60.0,
        language="hi-en",
        asr_confidence=0.95,
        turns=[
            Turn(
                turn_id=0,
                speaker=Speaker.AGENT,
                start_s=0.0,
                end_s=9.0,
                text=(
                    "Hello Ramesh Rao, main Ava bol rahi hoon Bharat FinServe se, "
                    "aapke overdue loan bhugtan ke baare mein call kiya hai."
                ),
                lang="hi-en",
                asr_conf=0.95,
            ),
            Turn(
                turn_id=1,
                speaker=Speaker.CUSTOMER,
                start_s=9.5,
                end_s=13.0,
                text="Ji Ramesh bol raha hoon.",
                lang="hi-en",
                asr_conf=0.95,
            ),
        ],
        outcome=Outcome(type="callback"),
    )
    (in_dir / "CALL-NAME-LEAK-01.json").write_text(call.model_dump_json(), encoding="utf-8")

    out_dir = tmp_path / "out"
    run_pipeline_sync(
        input_path=in_dir,
        out_dir=out_dir,
        sources_path=sources_path,
        workers=1,
        markdown_mode="all",
    )

    with AuditStore(out_dir / "vaudit.db") as store:
        persisted = store.get_report("CALL-NAME-LEAK-01")
        assert persisted is not None
        persisted_json = persisted.model_dump_json()
        assert "Ramesh" not in persisted_json
        assert "Rao" not in persisted_json
        assert "<CUSTOMER>" in persisted_json
        assert "Ramesh" not in render_markdown(persisted)

    md_text = (out_dir / "reports" / "CALL-NAME-LEAK-01.md").read_text(encoding="utf-8")
    assert "Ramesh" not in md_text
    assert "<CUSTOMER>" in md_text

    cli_res = CliRunner().invoke(app, ["report", "CALL-NAME-LEAK-01", "--out", str(out_dir)])
    assert cli_res.exit_code == 0, cli_res.output
    assert "Ramesh" not in cli_res.output
    assert "Rao" not in cli_res.output
    assert "<CUSTOMER>" in cli_res.output

    # Both DB-only (Docker output style) and calls-only (no sources.db) mask customer name.
    for data_dir_cand in (None, out_dir, in_dir):
        drill = load_call_drilldown(
            out_dir / "vaudit.db",
            "CALL-NAME-LEAK-01",
            data_dir=data_dir_cand,
        )
        assert drill is not None
        serialized = json.dumps(drill)
        assert "Ramesh" not in serialized
        assert "Rao" not in serialized
        assert "<CUSTOMER>" in serialized
