"""Markdown report renderer for VAudit."""

from __future__ import annotations

from pathlib import Path

from vaudit.contracts.models import CheckStatus, Report
from vaudit.normalise.mask import mask_text


def render_markdown(
    report: Report,
    *,
    customer_name: str | None = None,
) -> str:
    """Render a traceable per-call Markdown audit report with PII masked."""
    mask_map: dict[str, str] = {}
    priority = report.review_priority.value if report.review_priority else "none"
    counts_str = (
        f"{{S1: {report.counts.get('S1', 0)}, "
        f"S2: {report.counts.get('S2', 0)}, "
        f"S3: {report.counts.get('S3', 0)}, "
        f"S4: {report.counts.get('S4', 0)}, "
        f"needs_review: {report.counts.get('needs_review', 0)}}}"
    )

    lines: list[str] = [
        "---",
        f"report_id: {report.report_id}",
        f"call_id: {report.call_id}",
        f"catalogue_version: {report.catalogue_version}",
        f"pipeline_version: {report.pipeline_version}",
        f"judge: {report.judge.model}",
        f"verdict: {report.verdict.value}",
        f"review_priority: {priority}",
        f"counts: {counts_str}",
        f"content_hash: {report.content_hash}",
        "---",
        "",
        f"# Call {report.call_id}: {report.verdict.value.upper()}",
        "",
        "## Summary",
        f"- **VA ID**: `{report.meta.get('va_id', '')}` "
        f"(bot `{report.meta.get('bot_version', '')}`)",
        f"- **Language**: `{report.meta.get('language', '')}`",
        f"- **Data Snapshot**: `{report.data_snapshot_id or 'none'}`",
        f"- **Review Required**: `{report.review_required}` (priority: `{priority}`)",
        f"- **Content Hash**: `{report.content_hash}`",
        "",
        "## Policy Results",
        "",
        "| Policy | Type | Severity | Status | Confidence | Detector | Reason |",
        "|---|---|---|---|---|---|---|",
    ]

    evaluated = [
        r
        for r in report.results
        if r.status not in {CheckStatus.NOT_APPLICABLE, CheckStatus.NOT_IMPLEMENTED}
    ]
    n_not_impl = sum(1 for r in report.results if r.status == CheckStatus.NOT_IMPLEMENTED)
    n_not_app = sum(1 for r in report.results if r.status == CheckStatus.NOT_APPLICABLE)

    for res in evaluated:
        masked_reason, mask_map = mask_text(
            res.reason,
            customer_name=customer_name,
            mask_map=mask_map,
        )
        reason = masked_reason.replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {res.policy_id} | {res.check_type} | {res.severity.value} | "
            f"{res.status.value} | {res.confidence:.2f} | {res.detector} | {reason} |"
        )

    lines.append("")
    lines.append(
        f"_Skipped: {n_not_impl} not_implemented, {n_not_app} not_applicable._"
    )
    lines.append("")
    lines.append("## Evidence")
    lines.append("")

    findings_with_evidence = [r for r in evaluated if r.evidence]
    if not findings_with_evidence:
        lines.append("No turn-level findings recorded.")
    else:
        for res in findings_with_evidence:
            lines.append(f"### {res.policy_id} ({res.status.value}, {res.severity.value})")
            for ev in res.evidence:
                masked_quote, mask_map = mask_text(
                    ev.quote,
                    customer_name=customer_name,
                    mask_map=mask_map,
                )
                lines.append(
                    f"- **turn_id {ev.turn_id}** ({ev.start_s:.1f}s - {ev.end_s:.1f}s): "
                    f"> {masked_quote}"
                )
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def write_markdown_report(
    report: Report,
    out_dir: Path | str,
    *,
    customer_name: str | None = None,
) -> Path:
    """Write rendered Markdown report to <out_dir>/reports/<call_id>.md."""
    reports_dir = Path(out_dir) / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    out_path = reports_dir / f"{report.call_id}.md"
    out_path.write_text(
        render_markdown(report, customer_name=customer_name),
        encoding="utf-8",
    )
    return out_path
