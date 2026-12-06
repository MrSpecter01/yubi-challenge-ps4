"""Static summary.md and PNG chart bundle writer (WS6.4)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from vaudit.monitor.drift import DriftFinding
from vaudit.report._queries import SummaryMetrics, collect_summary_metrics
from vaudit.report.charts import generate_charts


def render_static_summary_markdown(
    metrics: SummaryMetrics,
    chart_paths: Sequence[Path],
) -> str:
    """Render the static out/summary.md Markdown document."""
    recon_status = "OK" if metrics.reconciliation_ok else "MISMATCH"
    total_reports = max(1, metrics.n_reports)

    lines: list[str] = [
        "# VAudit Run Summary",
        "",
        "## Run Metadata & Reconciliation",
        f"- **Run ID**: `{metrics.run_id}`",
        f"- **Catalogue Version**: `{metrics.catalogue_version}`",
        f"- **Judge**: `{metrics.judge_model}`",
        f"- **Throughput**: `{metrics.throughput_cps:.2f} calls/s`",
        f"- **Reconciliation**: ingested `{metrics.n_ingested}` = "
        f"reports `{metrics.n_reports}` + dlq `{metrics.n_dlq}` + "
        f"duplicates_skipped `{metrics.n_duplicates_skipped}` (`{recon_status}`)",
        "",
        "## Verdict Mix",
        "",
        "| Verdict | Count | Share |",
        "|---|---:|---:|",
    ]
    for verdict in ("pass", "pass_with_findings", "needs_review", "fail"):
        cnt = metrics.verdict_counts.get(verdict, 0)
        lines.append(f"| `{verdict}` | {cnt} | {100.0 * cnt / total_reports:.1f}% |")

    lines.extend(["", "## Top Violated Policies", ""])
    if metrics.top_policies:
        lines.extend(
            [
                "| Policy | Violations | Evaluated | Rate |",
                "|---|---:|---:|---:|",
            ]
        )
        for item in metrics.top_policies:
            rate = 100.0 * item.violations / max(1, item.evaluated)
            lines.append(
                f"| `{item.policy_id}` | {item.violations} | {item.evaluated} | {rate:.1f}% |"
            )
    else:
        lines.append("No policy violations recorded.")

    lines.extend(
        [
            "",
            "## Alerts, Review Queue & DLQ",
            f"- **S1 Alerts**: {metrics.s1_alerts.count} "
            f"(p50 `{metrics.s1_alerts.p50_latency_ms:.1f} ms`, "
            f"p95 `{metrics.s1_alerts.p95_latency_ms:.1f} ms`, "
            f"max `{metrics.s1_alerts.max_latency_ms:.1f} ms`)",
            "- **Review Queue (by priority)**: "
            + (
                ", ".join(
                    f"`{k}`={v}" for k, v in sorted(metrics.review_counts_by_priority.items())
                )
                or "empty"
            ),
            "- **DLQ**: "
            + (
                ", ".join(f"`{k}`={v}" for k, v in sorted(metrics.dlq_breakdown.items()))
                if metrics.dlq_breakdown
                else "0 entries"
            ),
            "",
            "## Drift Monitoring Alarms",
            "",
        ]
    )

    if metrics.drift_findings:
        lines.extend(
            [
                "| Date | Dimension | Group | Policy | Rate | Baseline | Threshold | Z-Score |",
                "|---|---|---|---|---:|---:|---:|---:|",
            ]
        )
        for finding in metrics.drift_findings:
            lines.append(
                f"| {finding.date} | `{finding.dimension}` | `{finding.group_value}` | "
                f"`{finding.policy_id}` | "
                f"{finding.rate:.1%} ({finding.n_violations}/{finding.n_calls}) | "
                f"{finding.baseline_rate:.1%} ({finding.baseline_source}) | "
                f"{finding.threshold:.1%} | {finding.z_score:.2f} |"
            )
    else:
        lines.append("No drift alarms triggered.")

    if metrics.bench is not None:
        bench = metrics.bench
        lines.extend(
            [
                "",
                "## Benchmark Headline",
                f"- **Split**: `{bench.split}` (`{bench.path}`)",
            ]
        )
        if bench.s1_j_recall is not None:
            lines.append(f"- **S1 J-Policy Recall**: `{bench.s1_j_recall:.4f}`")
        if bench.macro_f1 is not None:
            lines.append(f"- **Macro F1**: `{bench.macro_f1:.4f}`")
        if bench.j2_passed is not None:
            lines.append(f"- **J2 Gate**: `{'PASS' if bench.j2_passed else 'FAIL'}`")
        if bench.ece is not None:
            lines.append(f"- **ECE**: `{bench.ece:.4f}`")

    lines.extend(["", "## Charts", ""])
    for path in chart_paths:
        lines.append(f"![{path.stem}](charts/{path.name})")

    return "\n".join(lines).rstrip() + "\n"


def write_static_summary(
    out_dir: Path | str = "out",
    *,
    db_path: Path | str | None = None,
    bench_path: Path | str | None = None,
    drift_findings: Sequence[DriftFinding] | None = None,
    config_path: Path | str = "config/run.yaml",
) -> Path:
    """Write out/summary.md and out/charts/*.png from vaudit.db (+ optional bench.json)."""
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    metrics = collect_summary_metrics(
        out_root,
        db_path=db_path,
        bench_path=bench_path,
        drift_findings=drift_findings,
        config_path=config_path,
    )
    chart_paths = generate_charts(metrics, out_root / "charts")
    summary_md = render_static_summary_markdown(metrics, chart_paths)
    summary_path = out_root / "summary.md"
    summary_path.write_text(summary_md, encoding="utf-8")
    return summary_path


__all__ = ["render_static_summary_markdown", "write_static_summary"]
