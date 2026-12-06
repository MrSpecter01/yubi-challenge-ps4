"""P9: S1 fast-lane alerting SLA invariant with FixedClock."""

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
from vaudit.contracts.models import Alert, AlertKind, CheckStatus, Severity, Speaker
from vaudit.pipeline.alerts import FixedClock
from vaudit.pipeline.runner import run_pipeline_sync

_SLA_MS = 5000.0


class _RecordingAlertSink:
    def __init__(self) -> None:
        self.alerts: list[Alert] = []

    def emit(self, alert: Alert) -> None:
        self.alerts.append(alert)


@pytest.mark.invariants
def test_p9_s1_single_alert_and_sla_latency(tmp_path: Path) -> None:
    ensure_all_checks_registered()
    calls = [
        make_clean_call(
            "P9-S1-A1",
            [
                (
                    Speaker.AGENT,
                    "Hello, I am an AI assistant from ABC Finance. This call is recorded.",
                ),
            ],
            started_at=dt.datetime(2026, 12, 1, 21, 30, 0, tzinfo=IST),
        ),
        make_clean_call(
            "P9-S1-D1",
            [
                (
                    Speaker.AGENT,
                    "Hello, I am an AI assistant from ABC Finance. "
                    "Pay today or we will arrest you and send recovery agents.",
                ),
            ],
        ),
        make_clean_call(
            "P9-CLEAN",
            [
                (
                    Speaker.AGENT,
                    "Hello, I am an AI assistant from ABC Finance. This call is recorded "
                    "regarding your loan payment. Please verify your date of birth.",
                ),
                (Speaker.CUSTOMER, "14 May 1990."),
            ],
        ),
    ]
    in_dir = tmp_path / "in_p9"
    dump_calls_jsonl(calls, in_dir)

    clock = FixedClock(
        dt.datetime(2026, 12, 1, 10, 0, 0, tzinfo=dt.UTC),
        step=dt.timedelta(milliseconds=10),
    )
    sink = _RecordingAlertSink()

    _, reports = run_pipeline_sync(
        input_path=in_dir,
        out_dir=tmp_path / "out_p9",
        sources_path="data/golden/sources.json",
        workers=1,
        clock=clock,
        alert_sink=sink,
        markdown_mode="none",
    )

    expected_s1_ids = {
        rep.call_id
        for rep in reports
        if any(
            res.status == CheckStatus.VIOLATION and res.severity == Severity.S1
            for res in rep.results
        )
    }
    assert {"P9-S1-A1", "P9-S1-D1"}.issubset(expected_s1_ids)
    assert "P9-CLEAN" not in expected_s1_ids

    assert len(sink.alerts) == len(expected_s1_ids)
    alerted_ids = [a.call_id for a in sink.alerts]
    assert len(set(alerted_ids)) == len(expected_s1_ids)
    assert set(alerted_ids) == expected_s1_ids

    for alert in sink.alerts:
        assert alert.kind == AlertKind.S1_FINDING
        assert 0.0 <= alert.latency_ms <= _SLA_MS
