"""Report rendering, Rich console summary, static summary, and PNG charts (WS6.1, WS6.4)."""

from vaudit.report.charts import (
    generate_charts,
    render_b1_rate_chart,
    render_policy_f1_chart,
    render_verdict_mix_chart,
)
from vaudit.report.console import render_console_summary
from vaudit.report.markdown import render_markdown, write_markdown_report
from vaudit.report.static import render_static_summary_markdown, write_static_summary

__all__ = [
    "generate_charts",
    "render_b1_rate_chart",
    "render_console_summary",
    "render_markdown",
    "render_policy_f1_chart",
    "render_static_summary_markdown",
    "render_verdict_mix_chart",
    "write_markdown_report",
    "write_static_summary",
]
