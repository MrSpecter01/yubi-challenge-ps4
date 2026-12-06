"""Unit tests for WS5.1 SQLite store idempotency and query helpers."""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path

from pytest import LogCaptureFixture

from vaudit.catalogue import load_catalogue
from vaudit.contracts import (
    Alert,
    AlertKind,
    CheckResult,
    CheckStatus,
    DLQEntry,
    InteractionRecord,
    JudgeInfo,
    NormalisedTurn,
    Outcome,
    ReviewItem,
    ReviewPriority,
    RunManifest,
    Severity,
    Speaker,
)
from vaudit.pipeline.verdict import build_report
from vaudit.store import AuditStore


def _make_interaction(call_id: str = "C-STORE-1") -> InteractionRecord:
    ts = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.UTC)
    return InteractionRecord(
        call_id=call_id,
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
        ended_at=ts + dt.timedelta(minutes=1),
        duration_s=60.0,
        language="en",
        asr_confidence=0.95,
        turns=[
            NormalisedTurn(
                turn_id=0,
                speaker=Speaker.AGENT,
                start_s=0.0,
                end_s=3.0,
                text="Hello.",
                text_masked="Hello.",
                lang="en",
                asr_conf=0.95,
            )
        ],
        outcome=Outcome(type="callback"),
    )


def test_insert_report_idempotency_and_conflict_logging(
    tmp_path: Path, caplog: LogCaptureFixture
) -> None:
    cat = load_catalogue("config/catalogue.yaml")
    interaction = _make_interaction()
    pass_res = [
        CheckResult(
            policy_id="A1",
            check_type="H",
            status=CheckStatus.PASS,
            severity=Severity.S1,
            confidence=1.0,
            reason="Within window",
            detector="hard.a1",
        )
    ]
    fail_res = [
        CheckResult(
            policy_id="A1",
            check_type="H",
            status=CheckStatus.VIOLATION,
            severity=Severity.S1,
            confidence=1.0,
            reason="Outside window",
            detector="hard.a1",
        )
    ]
    rep1 = build_report(
        interaction, cat, pass_res, judge_info=JudgeInfo(provider="stub", model="stub@0.1")
    )
    rep_same = build_report(
        interaction, cat, pass_res, judge_info=JudgeInfo(provider="stub", model="stub@0.1")
    )
    rep_conflict = build_report(
        interaction, cat, fail_res, judge_info=JudgeInfo(provider="stub", model="stub@0.1")
    )

    with AuditStore(tmp_path / "vaudit.db") as store:
        assert store.insert_report(rep1) == "inserted"
        assert store.insert_report(rep_same) == "duplicate_same"

        with caplog.at_level(logging.ERROR):
            assert store.insert_report(rep_conflict) == "duplicate_conflict"
        assert any("content_hash mismatch" in rec.message for rec in caplog.records)
        assert store.count_reports() == 1
        assert len(store.list_reports()) == 1


def test_store_tables_and_query_helpers(tmp_path: Path) -> None:
    now = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.UTC)
    manifest = RunManifest(
        run_id="RUN-TEST1",
        started_at=now,
        finished_at=now + dt.timedelta(seconds=1),
        catalogue_version="1.0",
        judge=JudgeInfo(provider="stub", model="stub@0.1"),
        n_ingested=3,
        n_reports=1,
        n_dlq=1,
        n_duplicates_skipped=1,
        throughput_cps=3.0,
    )
    alert = Alert(
        alert_id="ALT-C1-S1",
        kind=AlertKind.S1_FINDING,
        call_id="C-1",
        policy_id="A1,D1",
        va_id="VA-01",
        bot_version="2.2.0",
        ingested_at=now,
        raised_at=now + dt.timedelta(milliseconds=12),
        latency_ms=12.0,
        message="S1 violation",
    )
    review = ReviewItem(call_id="C-1", priority=ReviewPriority.P0, reasons=["A1: violation"])
    dlq_entry = DLQEntry(
        call_id=None,
        raw_ref="bad.json",
        reason_code="MALFORMED_JSON",
        detail="bad json",
        attempts=1,
        at=now,
    )

    with AuditStore(tmp_path / "vaudit.db") as store:
        store.insert_run(manifest)
        store.insert_ingested("C-1", "RUN-TEST1", now)
        store.insert_alert(alert)
        store.insert_review_item(review)
        store.insert_dlq(dlq_entry)

        assert store.get_run("RUN-TEST1") == manifest
        assert store.count_ingested("RUN-TEST1") == 1
        assert store.count_alerts() == 1
        assert store.list_alerts("C-1")[0].policy_id == "A1,D1"
        assert store.count_review_queue() == 1
        assert store.list_review_items("open")[0].priority == ReviewPriority.P0
        assert store.count_dlq() == 1
        assert store.list_dlq()[0].reason_code == "MALFORMED_JSON"
        assert store.reconciliation_counts("RUN-TEST1") == {
            "ingested": 3,
            "reports": 1,
            "dlq": 1,
            "duplicates_skipped": 1,
        }
