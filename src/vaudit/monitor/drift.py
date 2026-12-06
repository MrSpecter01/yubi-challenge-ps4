"""Statistical drift detection and alerting (WS6.2, spec §11.3)."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml

from vaudit.contracts.models import Alert, AlertKind
from vaudit.monitor.aggregates import (
    DailyAggregate,
    GroupDimension,
    compute_daily_aggregates,
    materialize_daily_aggregates,
    rollup_aggregates,
    rollup_fleet_daily,
)
from vaudit.store.db import AuditStore

if TYPE_CHECKING:
    from vaudit.pipeline.alerts import AlertSink, Clock

BaselineSource = Literal["group", "fleet"]


@dataclass(frozen=True, slots=True)
class DriftConfig:
    """Configuration parameters for daily proportion-shift drift detection."""

    baseline_days: int = 3
    min_calls: int = 30
    z_threshold: float = 3.0
    delta_abs: float = 0.05


@dataclass(frozen=True, slots=True)
class DriftFinding:
    """Single detected violation-rate drift event on a day for a group and policy."""

    date: str
    dimension: GroupDimension
    group_value: str
    policy_id: str
    n_calls: int
    n_violations: int
    rate: float
    baseline_calls: int
    baseline_violations: int
    baseline_rate: float
    threshold: float
    z_score: float
    baseline_source: BaselineSource


def load_drift_config(config_path: Path | str = "config/run.yaml") -> DriftConfig:
    """Load drift detection parameters from config/run.yaml, falling back to defaults."""
    path = Path(config_path)
    if not path.is_file() and not path.is_absolute():
        repo_fallback = Path(__file__).resolve().parents[3] / path
        if repo_fallback.is_file():
            path = repo_fallback
    if not path.is_file():
        return DriftConfig()

    raw: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        return DriftConfig()
    drift_raw = raw.get("drift")
    if not isinstance(drift_raw, dict):
        return DriftConfig()

    return DriftConfig(
        baseline_days=int(drift_raw.get("baseline_days", 3)),
        min_calls=int(drift_raw.get("min_calls", 30)),
        z_threshold=float(drift_raw.get("z_threshold", 3.0)),
        delta_abs=float(drift_raw.get("delta_abs", 0.05)),
    )


def _trailing_window_dates(day: dt.date, baseline_days: int) -> list[str]:
    return [(day - dt.timedelta(days=offset)).isoformat() for offset in range(1, baseline_days + 1)]


def _compute_z_score(p_hat: float, p0: float, n_calls: int, baseline_calls: int) -> float:
    se = math.sqrt(p0 * (1.0 - p0) / n_calls)
    if se > 0.0:
        return round((p_hat - p0) / se, 3)
    # Smoothed SE solely for finite diagnostic z-score when baseline had 0 violations.
    p0_smooth = 0.5 / (baseline_calls + 1.0)
    se_smooth = math.sqrt(p0_smooth * (1.0 - p0_smooth) / n_calls)
    return round((p_hat - p0) / max(se_smooth, 1e-9), 3)


def detect_drift(
    aggregates: Sequence[DailyAggregate],
    *,
    config: DriftConfig | None = None,
    dimensions: Sequence[GroupDimension] = ("bot_version", "va_id"),
) -> list[DriftFinding]:
    """Apply trailing baseline z-score + delta_abs drift rule per (dimension, policy_id).

    When a newly introduced group (such as a new bot_version on launch day) has fewer than
    ``config.min_calls`` observations in the trailing baseline window, the detector falls back
    to the fleet-wide trailing baseline for that policy so release regressions are caught
    immediately on launch day without re-firing once the group establishes its own history.
    """
    if not aggregates:
        return []

    cfg = config or load_drift_config()
    parsed_dates = sorted({dt.date.fromisoformat(a.date) for a in aggregates})
    min_date = parsed_dates[0]
    fleet_daily = rollup_fleet_daily(aggregates)
    findings: list[DriftFinding] = []

    for dimension in dimensions:
        grouped = rollup_aggregates(aggregates, dimension)
        for (date_str, group_value, policy_id), (n_calls, n_violations) in sorted(grouped.items()):
            if n_calls < cfg.min_calls:
                continue

            day = dt.date.fromisoformat(date_str)
            if (day - min_date).days < cfg.baseline_days:
                continue

            window_dates = _trailing_window_dates(day, cfg.baseline_days)
            grp_calls = sum(
                grouped.get((wd, group_value, policy_id), (0, 0))[0] for wd in window_dates
            )
            grp_viols = sum(
                grouped.get((wd, group_value, policy_id), (0, 0))[1] for wd in window_dates
            )

            if grp_calls >= cfg.min_calls:
                bn, bv = grp_calls, grp_viols
                source: BaselineSource = "group"
            else:
                bn = sum(fleet_daily.get((wd, policy_id), (0, 0))[0] for wd in window_dates)
                bv = sum(fleet_daily.get((wd, policy_id), (0, 0))[1] for wd in window_dates)
                source = "fleet"

            if bn < cfg.min_calls or bn <= 0:
                continue

            p0 = bv / bn
            p_hat = n_violations / n_calls
            se = math.sqrt(p0 * (1.0 - p0) / n_calls)
            margin = max(cfg.z_threshold * se, cfg.delta_abs)
            threshold = p0 + margin

            if p_hat > threshold:
                findings.append(
                    DriftFinding(
                        date=date_str,
                        dimension=dimension,
                        group_value=group_value,
                        policy_id=policy_id,
                        n_calls=n_calls,
                        n_violations=n_violations,
                        rate=round(p_hat, 6),
                        baseline_calls=bn,
                        baseline_violations=bv,
                        baseline_rate=round(p0, 6),
                        threshold=round(threshold, 6),
                        z_score=_compute_z_score(p_hat, p0, n_calls, bn),
                        baseline_source=source,
                    )
                )

    findings.sort(key=lambda f: (f.date, f.dimension, f.policy_id, f.group_value))
    return findings


def build_drift_alert(
    finding: DriftFinding,
    *,
    clock: Clock | None = None,
) -> Alert:
    """Convert a DriftFinding into a canonical Alert contract model."""
    now = clock.now() if clock is not None else dt.datetime.now(dt.UTC)
    va_id = finding.group_value if finding.dimension == "va_id" else "*"
    bot_version = finding.group_value if finding.dimension == "bot_version" else "*"
    alert_id = (
        f"ALT-DRIFT-{finding.dimension}-{finding.group_value}-{finding.policy_id}-{finding.date}"
    )
    return Alert(
        alert_id=alert_id,
        kind=AlertKind.DRIFT,
        call_id=None,
        policy_id=finding.policy_id,
        va_id=va_id,
        bot_version=bot_version,
        ingested_at=now,
        raised_at=now,
        latency_ms=0.0,
        message=(
            f"Drift on {finding.dimension}={finding.group_value} policy={finding.policy_id} "
            f"date={finding.date}: rate={finding.rate:.1%} "
            f"({finding.n_violations}/{finding.n_calls}) "
            f"> threshold={finding.threshold:.1%} (baseline={finding.baseline_rate:.1%} "
            f"from {finding.baseline_source}, z={finding.z_score:.2f})"
        ),
    )


def emit_drift_alerts(
    findings: Sequence[DriftFinding],
    store: AuditStore,
    sink: AlertSink,
    *,
    clock: Clock | None = None,
) -> list[Alert]:
    """Emit drift findings through AlertSink idempotently (skipping already persisted alerts)."""
    existing_ids = {a.alert_id for a in store.list_alerts()}
    emitted: list[Alert] = []
    for finding in findings:
        alert = build_drift_alert(finding, clock=clock)
        if alert.alert_id in existing_ids:
            continue
        sink.emit(alert)
        existing_ids.add(alert.alert_id)
        emitted.append(alert)
    return emitted


def run_monitoring(
    out_dir: Path | str = "out",
    *,
    db_path: Path | str | None = None,
    config_path: Path | str = "config/run.yaml",
    dimensions: Sequence[GroupDimension] = ("bot_version", "va_id"),
    emit_alerts: bool = True,
    clock: Clock | None = None,
) -> tuple[list[DailyAggregate], list[DriftFinding], list[Alert]]:
    """Materialize agg_daily, detect drift, and optionally emit drift alerts."""
    out_root = Path(out_dir)
    resolved_db = Path(db_path) if db_path is not None else out_root / "vaudit.db"

    aggregates = materialize_daily_aggregates(resolved_db, compute_daily_aggregates(resolved_db))
    cfg = load_drift_config(config_path)
    findings = detect_drift(aggregates, config=cfg, dimensions=dimensions)

    emitted: list[Alert] = []
    if emit_alerts and findings:
        from vaudit.pipeline.alerts import CompositeAlertSink

        with AuditStore(resolved_db) as store:
            sink = CompositeAlertSink(store, out_root / "alerts.jsonl")
            emitted = emit_drift_alerts(findings, store, sink, clock=clock)

    return aggregates, findings, emitted


__all__ = [
    "BaselineSource",
    "DriftConfig",
    "DriftFinding",
    "build_drift_alert",
    "detect_drift",
    "emit_drift_alerts",
    "load_drift_config",
    "run_monitoring",
]
