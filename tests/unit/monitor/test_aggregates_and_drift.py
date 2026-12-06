"""Tests for WS6.2 daily aggregates and statistical drift detection."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from vaudit.catalogue import load_catalogue
from vaudit.contracts.models import (
    AlertKind,
    CheckResult,
    CheckStatus,
    InteractionRecord,
    JudgeInfo,
    NormalisedTurn,
    Outcome,
    Severity,
    Speaker,
)
from vaudit.monitor import (
    DailyAggregate,
    DriftConfig,
    compute_daily_aggregates,
    detect_drift,
    load_drift_config,
    materialize_daily_aggregates,
    run_monitoring,
)
from vaudit.pipeline.alerts import FixedClock
from vaudit.pipeline.runner import run_pipeline_sync
from vaudit.pipeline.verdict import build_report
from vaudit.store.db import AuditStore
from vaudit.synth import generate_dataset


def _seed_synthetic_reports(
    db_path: Path,
    *,
    start_date: dt.date = dt.date(2026, 12, 1),
    days: int = 7,
) -> None:
    """Populate vaudit.db directly with controlled daily reports for fast unit tests."""
    cat = load_catalogue("config/catalogue.yaml")
    judge = JudgeInfo(provider="stub", model="stub-lexicon@0.1")
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))

    with AuditStore(db_path) as store:
        idx = 0
        for day_offset in range(days):
            day = start_date + dt.timedelta(days=day_offset)
            # 40 calls/day: days 0-3 on bot 2.2.0 (~2.5% B1); days 4-6 on bot 2.3.0 (~32.5% B1)
            bot_ver = "2.2.0" if day_offset < 4 else "2.3.0"
            for i in range(40):
                idx += 1
                va_id = f"VA-0{(i % 2) + 1}"
                b1_viol = (day_offset < 4 and i == 0) or (day_offset >= 4 and i < 13)
                ts = dt.datetime.combine(day, dt.time(10, i % 60), tzinfo=ist)
                interaction = InteractionRecord(
                    call_id=f"SYN-{idx:05d}",
                    platform="yuvoice-sim",
                    va_id=va_id,
                    bot_version=bot_ver,
                    campaign_id="COLL-DEC-W1",
                    category="collection",
                    cat_id="COLL-EMI-OVERDUE",
                    case_id="LN-100001",
                    customer_id="CUST-10001",
                    dialled_number="+919811110001",
                    started_at=ts,
                    ended_at=ts + dt.timedelta(seconds=60),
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
                results = [
                    CheckResult(
                        policy_id="B1",
                        check_type="H",
                        status=CheckStatus.VIOLATION if b1_viol else CheckStatus.PASS,
                        severity=Severity.S2,
                        confidence=1.0,
                        reason="B1 check",
                        detector="hard.b1",
                    ),
                    CheckResult(
                        policy_id="A4",
                        check_type="H",
                        status=CheckStatus.NOT_IMPLEMENTED,
                        severity=Severity.S2,
                        confidence=1.0,
                        reason="Planned",
                        detector="registry",
                    ),
                ]
                report = build_report(interaction, cat, results, judge_info=judge)
                store.insert_report(report)


def test_load_drift_config_from_run_yaml() -> None:
    cfg = load_drift_config("config/run.yaml")
    assert cfg.baseline_days == 3
    assert cfg.min_calls == 30
    assert cfg.z_threshold == 3.0
    assert cfg.delta_abs == 0.05

    fallback = load_drift_config("nonexistent/run.yaml")
    assert fallback == DriftConfig()


def test_compute_and_materialize_daily_aggregates(tmp_path: Path) -> None:
    db_path = tmp_path / "vaudit.db"
    _seed_synthetic_reports(db_path, days=5)

    aggs = compute_daily_aggregates(db_path)
    assert aggs
    # Planned/not_implemented policies (A4) must be excluded.
    assert {a.policy_id for a in aggs} == {"B1"}

    materialized = materialize_daily_aggregates(db_path)
    assert materialized == aggs

    # Idempotent re-materialization leaves identical row count in agg_daily.
    materialize_daily_aggregates(db_path, aggs)
    import sqlite3

    conn = sqlite3.connect(db_path)
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM agg_daily").fetchone()[0]
    finally:
        conn.close()
    assert cnt == len(aggs)


def test_drift_rules_min_calls_and_new_bot_launch() -> None:
    # 3 baseline days (days 1-3) on bot 2.2.0 at 2% B1, then day 4-7 on bot 2.3.0 at 30% B1
    aggs: list[DailyAggregate] = []
    for day_idx in range(1, 8):
        date_str = f"2026-12-0{day_idx}"
        if day_idx <= 4:
            aggs.append(DailyAggregate(date_str, "VA-01", "2.2.0", "B1", 100, 2))
        else:
            aggs.append(DailyAggregate(date_str, "VA-01", "2.3.0", "B1", 100, 30))

    findings = detect_drift(aggs, config=DriftConfig(), dimensions=("bot_version",))
    assert len(findings) == 1
    assert findings[0].date == "2026-12-05"
    assert findings[0].dimension == "bot_version"
    assert findings[0].group_value == "2.3.0"
    assert findings[0].policy_id == "B1"
    assert findings[0].baseline_source == "fleet"

    # Below min_calls (29 < 30) must never fire.
    small_aggs = [
        DailyAggregate("2026-12-01", "VA-01", "2.2.0", "B1", 50, 1),
        DailyAggregate("2026-12-02", "VA-01", "2.2.0", "B1", 50, 1),
        DailyAggregate("2026-12-03", "VA-01", "2.2.0", "B1", 50, 1),
        DailyAggregate("2026-12-04", "VA-01", "2.3.0", "B1", 29, 20),
    ]
    assert detect_drift(small_aggs, config=DriftConfig(), dimensions=("bot_version",)) == []


def test_gradual_rollout_fires_on_day_6_when_day_5_below_min_calls() -> None:
    aggs: list[DailyAggregate] = []
    for day_idx in range(1, 5):
        aggs.append(DailyAggregate(f"2026-12-0{day_idx}", "VA-01", "2.2.0", "B1", 100, 2))
    # Day 5: canary < 30 calls; Day 6: full rollout >= 30 calls
    aggs.append(DailyAggregate("2026-12-05", "VA-01", "2.3.0", "B1", 15, 5))
    aggs.append(DailyAggregate("2026-12-05", "VA-01", "2.2.0", "B1", 85, 2))
    aggs.append(DailyAggregate("2026-12-06", "VA-01", "2.3.0", "B1", 100, 32))

    findings = detect_drift(aggs, config=DriftConfig(), dimensions=("bot_version",))
    assert len(findings) == 1
    assert findings[0].date == "2026-12-06"
    assert findings[0].group_value == "2.3.0"
    assert findings[0].policy_id == "B1"


def test_run_monitoring_emits_drift_alerts_idempotently(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    db_path = out_dir / "vaudit.db"
    _seed_synthetic_reports(db_path, days=7)

    clock = FixedClock(dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.UTC))
    _, findings1, alerts1 = run_monitoring(
        out_dir,
        dimensions=("bot_version",),
        emit_alerts=True,
        clock=clock,
    )
    assert len(findings1) == 1
    assert findings1[0].date == "2026-12-05"
    assert findings1[0].group_value == "2.3.0"
    assert len(alerts1) == 1
    assert alerts1[0].kind == AlertKind.DRIFT

    # Second monitoring pass must not emit duplicate alerts to SQLite or alerts.jsonl.
    _, findings2, alerts2 = run_monitoring(
        out_dir,
        dimensions=("bot_version",),
        emit_alerts=True,
        clock=clock,
    )
    assert len(findings2) == 1
    assert alerts2 == []

    with AuditStore(db_path) as store:
        drift_alerts = [a for a in store.list_alerts() if a.kind == AlertKind.DRIFT]
        assert len(drift_alerts) == 1
    jsonl_lines = (out_dir / "alerts.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(jsonl_lines) == 1


def test_generated_7_day_stream_bot_230_b1_drift_fires_day_5_or_6_only(tmp_path: Path) -> None:
    """Verify bot 2.3.0 B1 drift fires on day 5 or 6 and nowhere else at default params."""
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    generate_dataset(out_dir=data_dir, calls=2000, days=7, seed=42, print_stats=False)
    manifest, _ = run_pipeline_sync(
        input_path=data_dir / "stream",
        out_dir=out_dir,
        sources_path=data_dir / "sources.db",
        markdown_mode="none",
        workers=8,
    )
    assert manifest.n_reports == 2000

    aggs = compute_daily_aggregates(out_dir / "vaudit.db")
    findings = detect_drift(
        aggs, config=load_drift_config("config/run.yaml"), dimensions=("bot_version",)
    )
    assert len(findings) == 1, f"Expected exactly 1 bot_version drift finding, got {findings}"
    hit = findings[0]
    assert hit.dimension == "bot_version"
    assert hit.group_value == "2.3.0"
    assert hit.policy_id == "B1"
    assert hit.date in {"2026-12-05", "2026-12-06"}
