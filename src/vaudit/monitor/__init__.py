"""Continuous monitoring, daily aggregates, and drift detection (WS6.2)."""

from vaudit.monitor.aggregates import (
    DailyAggregate,
    GroupDimension,
    compute_daily_aggregates,
    materialize_daily_aggregates,
    rollup_aggregates,
    rollup_fleet_daily,
)
from vaudit.monitor.drift import (
    BaselineSource,
    DriftConfig,
    DriftFinding,
    build_drift_alert,
    detect_drift,
    emit_drift_alerts,
    load_drift_config,
    run_monitoring,
)

__all__ = [
    "BaselineSource",
    "DailyAggregate",
    "DriftConfig",
    "DriftFinding",
    "GroupDimension",
    "build_drift_alert",
    "compute_daily_aggregates",
    "detect_drift",
    "emit_drift_alerts",
    "load_drift_config",
    "materialize_daily_aggregates",
    "rollup_aggregates",
    "rollup_fleet_daily",
    "run_monitoring",
]
