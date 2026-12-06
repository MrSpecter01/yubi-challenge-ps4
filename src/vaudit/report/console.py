"""Rich console summary formatter for VAudit runs (WS6.1, spec §11.2)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from vaudit.monitor.drift import DriftFinding
from vaudit.report._queries import SummaryMetrics, collect_summary_metrics


def _build_reconciliation_line(metrics: SummaryMetrics) -> str:
    check_mark = "OK" if metrics.reconciliation_ok else "MISMATCH"
    return (
        f"ingested {metrics.n_ingested:,} = "
        f"reports {metrics.n_reports:,} + dlq {metrics.n_dlq:,} + "
        f"duplicates_skipped {metrics.n_duplicates_skipped:,} [{check_mark}]"
    )


def _render_to_console(metrics: SummaryMetrics, target_console: Console) -> None:
    target_console.print(
        Panel.fit(
            f"[bold]VAudit Run Summary[/bold]  "
            f"run_id=[cyan]{metrics.run_id}[/cyan]  "
            f"catalogue=[cyan]{metrics.catalogue_version}[/cyan]  "
            f"judge=[cyan]{metrics.judge_model}[/cyan]  "
            f"throughput=[green]{metrics.throughput_cps:.2f} calls/s[/green]\n"
            f"Reconciliation: [bold]{_build_reconciliation_line(metrics)}[/bold]",
            title="VAudit",
            border_style="blue",
        )
    )

    verdict_tbl = Table(title="Verdict Mix", box=box.SIMPLE_HEAD)
    verdict_tbl.add_column("Verdict", style="bold")
    verdict_tbl.add_column("Count", justify="right")
    verdict_tbl.add_column("Share", justify="right")
    total_reports = max(1, metrics.n_reports)
    for key in ("pass", "pass_with_findings", "needs_review", "fail"):
        cnt = metrics.verdict_counts.get(key, 0)
        verdict_tbl.add_row(key, f"{cnt:,}", f"{100.0 * cnt / total_reports:.1f}%")
    target_console.print(verdict_tbl)

    if metrics.top_policies:
        pol_tbl = Table(title="Top Violated Policies", box=box.SIMPLE_HEAD)
        pol_tbl.add_column("Policy", style="bold")
        pol_tbl.add_column("Violations", justify="right")
        pol_tbl.add_column("Evaluated", justify="right")
        pol_tbl.add_column("Rate", justify="right")
        for item in metrics.top_policies:
            rate = 100.0 * item.violations / max(1, item.evaluated)
            pol_tbl.add_row(
                item.policy_id,
                f"{item.violations:,}",
                f"{item.evaluated:,}",
                f"{rate:.1f}%",
            )
        target_console.print(pol_tbl)

    alerts_tbl = Table(title="Alerts & Queue", box=box.SIMPLE_HEAD)
    alerts_tbl.add_column("Category", style="bold")
    alerts_tbl.add_column("Details")
    alerts_tbl.add_row(
        "S1 Alerts",
        f"count={metrics.s1_alerts.count:,}, "
        f"p50={metrics.s1_alerts.p50_latency_ms:.1f}ms, "
        f"p95={metrics.s1_alerts.p95_latency_ms:.1f}ms",
    )
    alerts_tbl.add_row(
        "Review Queue",
        ", ".join(f"{k}={v}" for k, v in sorted(metrics.review_counts_by_priority.items()))
        or "empty",
    )
    alerts_tbl.add_row(
        "DLQ",
        ", ".join(f"{k}={v}" for k, v in sorted(metrics.dlq_breakdown.items()))
        if metrics.dlq_breakdown
        else "0 entries",
    )
    target_console.print(alerts_tbl)

    drift_tbl = Table(title="Drift Alarms", box=box.SIMPLE_HEAD)
    drift_tbl.add_column("Date")
    drift_tbl.add_column("Dimension")
    drift_tbl.add_column("Group")
    drift_tbl.add_column("Policy")
    drift_tbl.add_column("Rate", justify="right")
    drift_tbl.add_column("Baseline", justify="right")
    drift_tbl.add_column("Threshold", justify="right")
    if metrics.drift_findings:
        for finding in metrics.drift_findings:
            drift_tbl.add_row(
                finding.date,
                finding.dimension,
                finding.group_value,
                finding.policy_id,
                f"{finding.rate:.1%} ({finding.n_violations}/{finding.n_calls})",
                f"{finding.baseline_rate:.1%} ({finding.baseline_source})",
                f"{finding.threshold:.1%}",
            )
    else:
        drift_tbl.add_row("-", "-", "-", "none", "-", "-", "-")
    target_console.print(drift_tbl)

    if metrics.bench is not None:
        bench = metrics.bench
        parts = [f"split={bench.split}", f"path={bench.path}"]
        if bench.s1_j_recall is not None:
            parts.append(f"s1_j_recall={bench.s1_j_recall:.3f}")
        if bench.macro_f1 is not None:
            parts.append(f"macro_f1={bench.macro_f1:.3f}")
        if bench.j2_passed is not None:
            parts.append(f"j2_gate={'PASS' if bench.j2_passed else 'FAIL'}")
        target_console.print(
            Panel(" | ".join(parts), title="Benchmark Headline", border_style="green")
        )


def render_console_summary(
    out_dir: Path | str = "out",
    *,
    db_path: Path | str | None = None,
    bench_path: Path | str | None = None,
    drift_findings: Sequence[DriftFinding] | None = None,
    config_path: Path | str = "config/run.yaml",
    console: Console | None = None,
    print_to_console: bool = True,
) -> str:
    """Render a Rich console summary of the run, S1 alerts, drift alarms, and bench headline."""
    metrics = collect_summary_metrics(
        out_dir,
        db_path=db_path,
        bench_path=bench_path,
        drift_findings=drift_findings,
        config_path=config_path,
    )

    recorder = Console(record=True, width=110)
    _render_to_console(metrics, recorder)
    rendered_text = recorder.export_text()

    if print_to_console:
        target = console or Console()
        _render_to_console(metrics, target)

    return rendered_text


__all__ = ["render_console_summary"]
