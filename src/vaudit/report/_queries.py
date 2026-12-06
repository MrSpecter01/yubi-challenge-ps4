"""Shared read-only SQLite and bench.json summary queries for WS6 outputs."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vaudit.contracts.models import RunManifest
from vaudit.monitor.aggregates import DailyAggregate, compute_daily_aggregates
from vaudit.monitor.drift import DriftFinding, detect_drift, load_drift_config


@dataclass(frozen=True, slots=True)
class PolicyViolationCount:
    """Aggregate violation and evaluation counts for a single policy."""

    policy_id: str
    violations: int
    evaluated: int


@dataclass(frozen=True, slots=True)
class AlertSummary:
    """Summary statistics for persisted S1 alerts."""

    count: int
    p50_latency_ms: float
    p95_latency_ms: float
    max_latency_ms: float


@dataclass(frozen=True, slots=True)
class BenchHeadline:
    """Flexible summary of out/bench/bench.json for console, static summary, and dashboard."""

    path: Path
    split: str
    per_policy: dict[str, dict[str, Any]]
    macro_f1: float | None
    s1_j_recall: float | None
    j2_passed: bool | None
    ece: float | None
    calibration_bins: list[dict[str, Any]]
    language_slices: dict[str, dict[str, Any]]
    throughput: dict[str, Any]
    cost: dict[str, Any]
    raw: dict[str, Any] = field(repr=False)


@dataclass(frozen=True, slots=True)
class SummaryMetrics:
    """Complete read-only summary snapshot of an audit output directory."""

    db_path: Path
    run_id: str
    catalogue_version: str
    judge_model: str
    n_ingested: int
    n_reports: int
    n_dlq: int
    n_duplicates_skipped: int
    throughput_cps: float
    reconciliation_ok: bool
    verdict_counts: dict[str, int]
    top_policies: list[PolicyViolationCount]
    s1_alerts: AlertSummary
    dlq_breakdown: dict[str, int]
    review_counts_by_priority: dict[str, int]
    review_counts_by_status: dict[str, int]
    aggregates: list[DailyAggregate]
    drift_findings: list[DriftFinding]
    persisted_drift_alerts: int
    bench: BenchHeadline | None


def _percentile(values: Sequence[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    pos = q * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return round(ordered[lo], 3)
    frac = pos - lo
    return round(ordered[lo] * (1.0 - frac) + ordered[hi] * frac, 3)


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise FileNotFoundError(f"Audit database not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _normalise_per_policy(raw_pp: Any) -> dict[str, dict[str, Any]]:
    if isinstance(raw_pp, dict):
        return {str(k): dict(v) for k, v in raw_pp.items() if isinstance(v, dict)}
    if isinstance(raw_pp, list):
        out: dict[str, dict[str, Any]] = {}
        for item in raw_pp:
            if isinstance(item, dict) and item.get("policy_id"):
                pid = str(item["policy_id"])
                out[pid] = dict(item)
        return out
    return {}


def load_bench_headline(bench_path: Path | str) -> BenchHeadline | None:
    """Parse bench.json if present and valid; return None if missing."""
    path = Path(bench_path)
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return None

    per_policy = _normalise_per_policy(raw.get("per_policy") or raw.get("policies"))
    f1_vals = [
        float(m["f1"])
        for m in per_policy.values()
        if isinstance(m.get("f1"), int | float)
    ]
    macro_f1 = raw.get("macro_f1")
    if macro_f1 is None and f1_vals:
        macro_f1 = round(sum(f1_vals) / len(f1_vals), 4)
    elif isinstance(macro_f1, int | float):
        macro_f1 = float(macro_f1)
    else:
        macro_f1 = None

    summary_block = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    gates_block = raw.get("gates") if isinstance(raw.get("gates"), dict) else {}
    s1_recall = raw.get(
        "s1_j_recall",
        raw.get(
            "j2_s1_recall",
            summary_block.get("s1_j_recall", gates_block.get("j2_s1_recall_actual")),
        ),
    )
    s1_j_recall = float(s1_recall) if isinstance(s1_recall, int | float) else None

    gate_val = raw.get(
        "j2_passed",
        raw.get("gate_passed", summary_block.get("j2_passed", gates_block.get("j2_passed"))),
    )
    j2_passed = bool(gate_val) if isinstance(gate_val, bool) else None

    cal_raw = raw.get("calibration") if isinstance(raw.get("calibration"), dict) else {}
    cal_overall = cal_raw.get("overall") if isinstance(cal_raw.get("overall"), dict) else {}
    ece_raw = cal_raw.get("ece", cal_overall.get("ece", raw.get("ece")))
    ece = float(ece_raw) if isinstance(ece_raw, int | float) else None
    bins_raw = cal_raw.get("bins") or cal_overall.get("bins") or []
    cal_bins = (
        [dict(b) for b in bins_raw if isinstance(b, dict)] if isinstance(bins_raw, list) else []
    )

    lang_raw = raw.get("language_slices") or raw.get("languages") or {}
    lang_slices = (
        {str(k): dict(v) for k, v in lang_raw.items() if isinstance(v, dict)}
        if isinstance(lang_raw, dict)
        else {}
    )
    throughput = dict(raw["throughput"]) if isinstance(raw.get("throughput"), dict) else {}
    cost = dict(raw["cost"]) if isinstance(raw.get("cost"), dict) else {}

    return BenchHeadline(
        path=path,
        split=str(raw.get("split", "heldout")),
        per_policy=per_policy,
        macro_f1=macro_f1,
        s1_j_recall=s1_j_recall,
        j2_passed=j2_passed,
        ece=ece,
        calibration_bins=cal_bins,
        language_slices=lang_slices,
        throughput=throughput,
        cost=cost,
        raw=raw,
    )


def collect_summary_metrics(
    out_dir: Path | str = "out",
    *,
    db_path: Path | str | None = None,
    bench_path: Path | str | None = None,
    drift_findings: Sequence[DriftFinding] | None = None,
    config_path: Path | str = "config/run.yaml",
) -> SummaryMetrics:
    """Query vaudit.db (read-only) and optional bench.json into a unified SummaryMetrics."""
    out_root = Path(out_dir)
    resolved_db = Path(db_path) if db_path is not None else out_root / "vaudit.db"
    resolved_bench = (
        Path(bench_path) if bench_path is not None else out_root / "bench" / "bench.json"
    )

    conn = _open_readonly(resolved_db)
    try:
        run_row = conn.execute(
            "SELECT manifest FROM runs ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        manifest = (
            RunManifest.model_validate_json(run_row["manifest"])
            if run_row is not None
            else None
        )

        verdict_counts: dict[str, int] = {
            "pass": 0,
            "pass_with_findings": 0,
            "needs_review": 0,
            "fail": 0,
        }
        for row in conn.execute(
            "SELECT verdict, COUNT(*) AS cnt FROM reports GROUP BY verdict"
        ).fetchall():
            verdict_counts[str(row["verdict"])] = int(row["cnt"])

        n_reports_db = sum(verdict_counts.values())
        n_dlq_db = int(conn.execute("SELECT COUNT(*) AS cnt FROM dlq").fetchone()["cnt"])
        n_ingested_db = int(
            conn.execute("SELECT COUNT(DISTINCT call_id) AS cnt FROM ingested").fetchone()["cnt"]
        )

        top_rows = conn.execute(
            """
            SELECT policy_id,
                   SUM(CASE WHEN status = 'violation' THEN 1 ELSE 0 END) AS violations,
                   SUM(CASE WHEN status NOT IN ('not_applicable', 'not_implemented')
                            THEN 1 ELSE 0 END) AS evaluated
            FROM results
            GROUP BY policy_id
            HAVING violations > 0
            ORDER BY violations DESC, policy_id ASC
            LIMIT 10
            """
        ).fetchall()
        top_policies = [
            PolicyViolationCount(
                policy_id=str(r["policy_id"]),
                violations=int(r["violations"] or 0),
                evaluated=int(r["evaluated"] or 0),
            )
            for r in top_rows
        ]

        s1_latencies = [
            float(r["latency_ms"])
            for r in conn.execute(
                "SELECT latency_ms FROM alerts WHERE kind = 'S1_finding'"
            ).fetchall()
        ]
        s1_alerts = AlertSummary(
            count=len(s1_latencies),
            p50_latency_ms=_percentile(s1_latencies, 0.50),
            p95_latency_ms=_percentile(s1_latencies, 0.95),
            max_latency_ms=round(max(s1_latencies), 3) if s1_latencies else 0.0,
        )

        persisted_drift_alerts = int(
            conn.execute(
                "SELECT COUNT(*) AS cnt FROM alerts WHERE kind = 'drift'"
            ).fetchone()["cnt"]
        )

        dlq_breakdown = {
            str(r["reason_code"]): int(r["cnt"])
            for r in conn.execute(
                "SELECT reason_code, COUNT(*) AS cnt FROM dlq "
                "GROUP BY reason_code ORDER BY cnt DESC"
            ).fetchall()
        }

        review_by_priority = {
            str(r["priority"]): int(r["cnt"])
            for r in conn.execute(
                "SELECT priority, COUNT(*) AS cnt FROM review_queue "
                "GROUP BY priority ORDER BY priority ASC"
            ).fetchall()
        }
        review_by_status = {
            str(r["status"]): int(r["cnt"])
            for r in conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM review_queue "
                "GROUP BY status ORDER BY status ASC"
            ).fetchall()
        }

        cat_ver = ""
        if manifest is not None:
            cat_ver = manifest.catalogue_version
        else:
            cat_row = conn.execute("SELECT catalogue_version FROM reports LIMIT 1").fetchone()
            if cat_row is not None:
                cat_ver = str(cat_row["catalogue_version"])
    finally:
        conn.close()

    n_ingested = manifest.n_ingested if manifest is not None else n_ingested_db
    n_reports = manifest.n_reports if manifest is not None else n_reports_db
    n_dlq = manifest.n_dlq if manifest is not None else n_dlq_db
    n_dups = manifest.n_duplicates_skipped if manifest is not None else 0
    reconciliation_ok = n_ingested == (n_reports + n_dlq + n_dups)

    aggregates = compute_daily_aggregates(resolved_db)
    resolved_drift = (
        list(drift_findings)
        if drift_findings is not None
        else detect_drift(aggregates, config=load_drift_config(config_path))
    )
    bench = load_bench_headline(resolved_bench)

    return SummaryMetrics(
        db_path=resolved_db,
        run_id=manifest.run_id if manifest is not None else "unknown",
        catalogue_version=cat_ver or "unknown",
        judge_model=manifest.judge.model if manifest is not None else "unknown",
        n_ingested=n_ingested,
        n_reports=n_reports,
        n_dlq=n_dlq,
        n_duplicates_skipped=n_dups,
        throughput_cps=manifest.throughput_cps if manifest is not None else 0.0,
        reconciliation_ok=reconciliation_ok,
        verdict_counts=verdict_counts,
        top_policies=top_policies,
        s1_alerts=s1_alerts,
        dlq_breakdown=dlq_breakdown,
        review_counts_by_priority=review_by_priority,
        review_counts_by_status=review_by_status,
        aggregates=aggregates,
        drift_findings=resolved_drift,
        persisted_drift_alerts=persisted_drift_alerts,
        bench=bench,
    )
