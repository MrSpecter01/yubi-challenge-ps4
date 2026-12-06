"""5-page read-only Streamlit dashboard for VAudit (WS6.3, spec §11.4)."""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from dashboard.data import (
    list_call_summaries,
    load_benchmark_data,
    load_call_drilldown,
    load_overview_data,
    load_review_queue,
    load_trends_and_drift_data,
)

PAGES: tuple[str, ...] = (
    "Overview",
    "Trends & Drift",
    "Call Drill-Down",
    "Review Queue",
    "Benchmarks",
)


def _render_overview(db_path: Path) -> None:
    st.header("Overview")
    data = load_overview_data(db_path)

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Reports", f"{data['n_reports']:,}")
    c2.metric("Fail Rate", f"{data['fail_rate']:.1%}", f"{data['fail_count']} fail")
    c3.metric("S1 Alerts", f"{data['s1_alert_count']:,}", f"p95 {data['s1_p95_ms']:.1f} ms")
    c4.metric(
        "Review Queue", f"{data['review_open_count']:,}", f"total {data['review_total_count']}"
    )
    c5.metric("DLQ", f"{data['n_dlq']:,}", f"{data['throughput_cps']:.1f} calls/s")

    recon = (
        f"Reconciliation: ingested {data['n_ingested']:,} = "
        f"reports {data['n_reports']:,} + dlq {data['n_dlq']:,} + "
        f"duplicates_skipped {data['n_duplicates_skipped']:,}"
    )
    if data["reconciliation_ok"]:
        st.success(f"{recon} (OK)")
    else:
        st.error(f"{recon} (MISMATCH)")

    col_left, col_right = st.columns(2)
    with col_left:
        st.subheader("Verdict Mix")
        st.bar_chart(data["verdict_mix"])
    with col_right:
        st.subheader("Top Violated Policies")
        if data["top_policies"]:
            st.dataframe(data["top_policies"], use_container_width=True, hide_index=True)
        else:
            st.info("No policy violations recorded.")

    if data["dlq_breakdown"]:
        st.subheader("DLQ Breakdown")
        st.json(data["dlq_breakdown"])


def _render_trends_and_drift(db_path: Path) -> None:
    st.header("Trends & Drift")
    data = load_trends_and_drift_data(db_path)

    st.subheader("Drift Alarms")
    if data["drift_findings"]:
        st.dataframe(data["drift_findings"], use_container_width=True, hide_index=True)
    else:
        st.info("No drift alarms triggered.")

    if not data["policies"]:
        st.info("No daily aggregate data available.")
        return

    selected_policy = st.selectbox(
        "Policy",
        options=data["policies"],
        index=data["policies"].index("B1") if "B1" in data["policies"] else 0,
    )
    dim = st.radio("Group By", options=["bot_version", "va_id"], horizontal=True)

    rows = data["by_bot_version"] if dim == "bot_version" else data["by_va_id"]
    filtered = [r for r in rows if r["policy_id"] == selected_policy]

    pivot: dict[str, dict[str, float]] = {}
    for row in filtered:
        pivot.setdefault(row["date"], {})[str(row[dim])] = round(row["rate"] * 100.0, 2)
    if pivot:
        st.subheader(f"Daily {selected_policy} Violation Rate (%) by {dim}")
        st.line_chart(pivot)
        st.dataframe(filtered, use_container_width=True, hide_index=True)


def _render_call_drilldown(db_path: Path, data_dir: Path | None) -> None:
    st.header("Call Drill-Down (Masked Transcript Only)")
    col_f1, col_f2, col_f3 = st.columns(3)
    verdict_filter = col_f1.selectbox(
        "Verdict", options=["All", "fail", "needs_review", "pass_with_findings", "pass"]
    )
    policy_filter = col_f2.text_input("Violated Policy ID (e.g. B1, E1)", value="").strip()
    search_text = col_f3.text_input("Search Call / VA ID", value="").strip()

    calls = list_call_summaries(
        db_path,
        verdict=None if verdict_filter == "All" else verdict_filter,
        policy_id=policy_filter or None,
        search=search_text or None,
    )
    if not calls:
        st.info("No matching calls found.")
        return

    options = [
        f"{c['call_id']} | {c['verdict']} | {c['va_id']} | bot {c['bot_version']}"
        for c in calls
    ]
    chosen_idx = st.selectbox(
        "Select Call", options=range(len(calls)), format_func=lambda i: options[i]
    )
    call_id = calls[chosen_idx]["call_id"]

    detail = load_call_drilldown(db_path, call_id, data_dir=data_dir)
    if detail is None:
        st.warning(f"Report not found for {call_id}")
        return

    st.subheader(f"{detail['call_id']} — {detail['verdict'].upper()}")
    st.caption(
        f"VA: {detail['meta'].get('va_id')} | Bot: {detail['meta'].get('bot_version')} | "
        f"Lang: {detail['meta'].get('language')} | Source: {detail['transcript_source']}"
    )

    st.subheader("Transcript (PII Masked)")
    for turn in detail["turns"]:
        badge = (
            f" **[EVIDENCE: {', '.join(turn['highlighted_policies'])}]**"
            if turn["is_evidence"]
            else ""
        )
        header = (
            f"Turn {turn['turn_id']} · {turn['speaker']} "
            f"({turn['start_s']:.1f}s - {turn['end_s']:.1f}s){badge}"
        )
        if turn["is_evidence"]:
            st.warning(f"{header}\n\n{turn['text_masked']}")
        else:
            st.markdown(f"**{header}**  \n{turn['text_masked']}")

    st.subheader("Policy Check Results")
    st.dataframe(detail["results"], use_container_width=True, hide_index=True)

    st.download_button(
        "Download Masked Markdown Report",
        data=detail["markdown_report"],
        file_name=f"{detail['call_id']}.md",
        mime="text/markdown",
    )


def _render_review_queue(db_path: Path) -> None:
    st.header("Review Queue")
    col1, col2 = st.columns(2)
    prio = col1.selectbox("Priority", options=["All", "P0", "P1", "P2", "P3"])
    status = col2.selectbox("Status", options=["All", "open", "confirmed", "rejected"])

    items = load_review_queue(
        db_path,
        priority=None if prio == "All" else prio,
        status=None if status == "All" else status,
    )
    st.metric("Matching Queue Items", len(items))
    if items:
        st.dataframe(items, use_container_width=True, hide_index=True)
    else:
        st.info("Review queue is empty for the selected filters.")


def _render_benchmarks(bench_path: Path) -> None:
    st.header("Benchmarks")
    data = load_benchmark_data(bench_path)
    if not data["available"]:
        st.info(
            f"Benchmark artifact not found at `{data['path']}`. Run `vaudit bench` to populate."
        )
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Split", data["split"])
    c2.metric("Macro F1", f"{data['macro_f1']:.3f}" if data["macro_f1"] is not None else "n/a")
    c3.metric(
        "S1 J-Recall",
        f"{data['s1_j_recall']:.3f}" if data["s1_j_recall"] is not None else "n/a",
        "PASS" if data["j2_passed"] else ("FAIL" if data["j2_passed"] is False else None),
    )
    c4.metric("ECE", f"{data['ece']:.4f}" if data["ece"] is not None else "n/a")

    if data["per_policy"]:
        st.subheader("Per-Policy Precision / Recall / F1")
        st.dataframe(data["per_policy"], use_container_width=True, hide_index=True)

    if data["calibration_bins"]:
        st.subheader("Calibration Bins")
        st.dataframe(data["calibration_bins"], use_container_width=True, hide_index=True)

    if data["language_slices"]:
        st.subheader("Language Slices")
        st.dataframe(data["language_slices"], use_container_width=True, hide_index=True)


def main() -> None:
    st.set_page_config(page_title="VAudit Dashboard", layout="wide")
    st.sidebar.title("VAudit Monitor")

    db_input = st.sidebar.text_input("SQLite DB Path", value="out/vaudit.db")
    bench_input = st.sidebar.text_input("Benchmark JSON Path", value="out/bench/bench.json")
    data_input = st.sidebar.text_input("Data Root (optional transcripts)", value="data")
    page = st.sidebar.radio("Page", options=PAGES)

    db_path = Path(db_input)
    bench_path = Path(bench_input)
    data_dir = Path(data_input) if data_input.strip() else None

    if page != "Benchmarks" and not db_path.is_file():
        st.warning(
            f"Audit database not found at `{db_path}`. Run `vaudit demo` or `vaudit run` first."
        )
        return

    if page == "Overview":
        _render_overview(db_path)
    elif page == "Trends & Drift":
        _render_trends_and_drift(db_path)
    elif page == "Call Drill-Down":
        _render_call_drilldown(db_path, data_dir)
    elif page == "Review Queue":
        _render_review_queue(db_path)
    elif page == "Benchmarks":
        _render_benchmarks(bench_path)


if __name__ == "__main__":
    main()
