"""Unit tests for WS5.5 fast-lane S1 alerts, injectable Clock, and review queue."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from vaudit.catalogue import load_catalogue
from vaudit.contracts import (
    CheckResult,
    CheckStatus,
    InteractionRecord,
    JudgeInfo,
    NormalisedTurn,
    Outcome,
    ReviewPriority,
    Severity,
    Speaker,
)
from vaudit.pipeline.alerts import (
    CompositeAlertSink,
    FixedClock,
    build_review_item,
    build_s1_alert,
    should_qa_sample,
)
from vaudit.pipeline.runner import run_pipeline_sync
from vaudit.pipeline.verdict import build_report
from vaudit.store import AuditStore


def test_fixed_clock_and_composite_alert_sink(tmp_path: Path) -> None:
    t0 = dt.datetime(2026, 12, 1, 10, 0, 0, tzinfo=dt.UTC)
    clock = FixedClock(t0, step=dt.timedelta(milliseconds=25))
    ingested_at = clock.now()

    s1_res = [
        CheckResult(
            policy_id="D1",
            check_type="J",
            status=CheckStatus.VIOLATION,
            severity=Severity.S1,
            confidence=0.9,
            reason="Threat detected",
            detector="judge.d1",
        ),
        CheckResult(
            policy_id="A1",
            check_type="H",
            status=CheckStatus.VIOLATION,
            severity=Severity.S1,
            confidence=1.0,
            reason="Outside calling hours",
            detector="hard.a1",
        ),
    ]
    alert = build_s1_alert(
        call_id="C-ALERT-1",
        va_id="VA-01",
        bot_version="2.2.0",
        s1_results=s1_res,
        ingested_at=ingested_at,
        clock=clock,
    )
    assert alert.latency_ms == 25.0
    assert alert.policy_id == "A1,D1"

    console_msgs: list[str] = []
    alerts_jsonl = tmp_path / "alerts.jsonl"
    with AuditStore(tmp_path / "vaudit.db") as store:
        sink = CompositeAlertSink(store, alerts_jsonl, console_fn=console_msgs.append)
        sink.emit(alert)
        assert store.count_alerts() == 1
        assert len(console_msgs) == 1

    lines = alerts_jsonl.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["policy_id"] == "A1,D1"


def test_golden_s1_alerts_and_qa_review_queue(tmp_path: Path) -> None:
    base_ts = dt.datetime(2026, 12, 1, 12, 0, 0, tzinfo=dt.UTC)
    clock = FixedClock(base_ts, step=dt.timedelta(milliseconds=5))
    out_dir = tmp_path / "out"

    manifest, reports = run_pipeline_sync(
        input_path="data/golden",
        out_dir=out_dir,
        workers=4,
        clock=clock,
        qa_sample_rate=1.0,  # verify QA sample path on passing calls
    )
    assert manifest.n_reports == 8

    expected_s1_calls = {
        rep.call_id
        for rep in reports
        if any(
            res.status == CheckStatus.VIOLATION and res.severity == Severity.S1
            for res in rep.results
        )
    }
    expected_non_review_calls = {
        rep.call_id for rep in reports if not rep.review_required
    }

    with AuditStore(out_dir / "vaudit.db") as store:
        alerts = store.list_alerts()
        alerted_calls = [a.call_id for a in alerts]
        # Exactly one alert per S1 call
        assert len(alerted_calls) == len(set(alerted_calls))
        assert set(alerted_calls) == expected_s1_calls
        assert all(a.latency_ms > 0.0 for a in alerts)

        review_items = store.list_review_items()
        assert len(review_items) == len(reports)
        p0_calls = {r.call_id for r in review_items if r.priority == ReviewPriority.P0}
        assert p0_calls == expected_s1_calls
        p3_calls = {r.call_id for r in review_items if r.priority == ReviewPriority.P3}
        assert p3_calls == expected_non_review_calls

    jsonl_lines = (out_dir / "alerts.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(jsonl_lines) == len(alerts)


def test_qa_sample_rate_and_review_item() -> None:
    sampled = sum(1 for i in range(1000) if should_qa_sample(f"CALL-{i:04d}", qa_rate=0.05))
    assert 20 <= sampled <= 85

    cat = load_catalogue("config/catalogue.yaml")
    ts = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.UTC)
    interaction = InteractionRecord(
        call_id="C-QA-1",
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
                end_s=2.0,
                text="Hello",
                text_masked="Hello",
                lang="en",
                asr_conf=0.95,
            )
        ],
        outcome=Outcome(type="callback"),
    )
    rep = build_report(
        interaction,
        cat,
        [
            CheckResult(
                policy_id="A1",
                check_type="H",
                status=CheckStatus.PASS,
                severity=Severity.S1,
                confidence=1.0,
                reason="ok",
                detector="hard.a1",
            )
        ],
        judge_info=JudgeInfo(provider="stub", model="stub@0.1"),
    )
    qa_item = build_review_item(rep, qa_rate=1.0)
    assert qa_item is not None
    assert qa_item.priority == ReviewPriority.P3
    assert qa_item.reasons == ["qa_sample"]
