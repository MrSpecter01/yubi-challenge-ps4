"""Pure read-only data loaders for the 5-page VAudit dashboard (WS6.3, spec §11.4)."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path
from typing import Any

from vaudit.contracts.models import CallRecord, CheckStatus, Report
from vaudit.monitor.aggregates import compute_daily_aggregates, rollup_aggregates
from vaudit.monitor.drift import detect_drift, load_drift_config
from vaudit.normalise.mask import mask_text
from vaudit.pipeline.enrichment import lookup_customer_name_from_paths
from vaudit.report._queries import collect_summary_metrics, load_bench_headline
from vaudit.report.markdown import render_markdown


def _open_readonly(db_path: Path | str) -> sqlite3.Connection:
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"Audit database not found: {path}")
    conn = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _has_tables(db_path: Path | str, required: tuple[str, ...]) -> bool:
    """Return True if db_path exists, is non-empty, and contains all required tables."""
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"Audit database not found: {path}")
    if path.stat().st_size == 0:
        return False
    conn = _open_readonly(path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        existing = {str(r["name"]) for r in rows}
        return all(tbl in existing for tbl in required)
    except sqlite3.DatabaseError:
        return False
    finally:
        conn.close()


def load_overview_data(db_path: Path | str = "out/vaudit.db") -> dict[str, Any]:
    """Page 1 (Overview): KPI tiles, verdict mix, top policies, DLQ, and reconciliation."""
    db = Path(db_path)
    if not _has_tables(db, ("runs", "reports", "results", "alerts", "review_queue", "dlq")):
        return {
            "run_id": "",
            "catalogue_version": "",
            "judge_model": "",
            "throughput_cps": 0.0,
            "n_ingested": 0,
            "n_reports": 0,
            "n_dlq": 0,
            "n_duplicates_skipped": 0,
            "reconciliation_ok": True,
            "fail_count": 0,
            "fail_rate": 0.0,
            "s1_alert_count": 0,
            "s1_p50_ms": 0.0,
            "s1_p95_ms": 0.0,
            "review_open_count": 0,
            "review_total_count": 0,
            "review_counts_by_priority": {},
            "verdict_mix": {
                "pass": 0,
                "pass_with_findings": 0,
                "needs_review": 0,
                "fail": 0,
            },
            "top_policies": [],
            "dlq_breakdown": {},
            "drift_alarm_count": 0,
        }
    metrics = collect_summary_metrics(db.parent, db_path=db)
    total_reports = max(1, metrics.n_reports)
    fail_count = metrics.verdict_counts.get("fail", 0)
    review_open = metrics.review_counts_by_status.get("open", 0)
    review_total = sum(metrics.review_counts_by_status.values())

    return {
        "run_id": metrics.run_id,
        "catalogue_version": metrics.catalogue_version,
        "judge_model": metrics.judge_model,
        "throughput_cps": metrics.throughput_cps,
        "n_ingested": metrics.n_ingested,
        "n_reports": metrics.n_reports,
        "n_dlq": metrics.n_dlq,
        "n_duplicates_skipped": metrics.n_duplicates_skipped,
        "reconciliation_ok": metrics.reconciliation_ok,
        "fail_count": fail_count,
        "fail_rate": round(fail_count / total_reports, 4),
        "s1_alert_count": metrics.s1_alerts.count,
        "s1_p50_ms": metrics.s1_alerts.p50_latency_ms,
        "s1_p95_ms": metrics.s1_alerts.p95_latency_ms,
        "review_open_count": review_open,
        "review_total_count": review_total,
        "review_counts_by_priority": dict(metrics.review_counts_by_priority),
        "verdict_mix": dict(metrics.verdict_counts),
        "top_policies": [
            {
                "policy_id": p.policy_id,
                "violations": p.violations,
                "evaluated": p.evaluated,
                "rate": round(p.violations / max(1, p.evaluated), 4),
            }
            for p in metrics.top_policies
        ],
        "dlq_breakdown": dict(metrics.dlq_breakdown),
        "drift_alarm_count": len(metrics.drift_findings),
    }


def load_trends_and_drift_data(
    db_path: Path | str = "out/vaudit.db",
    *,
    config_path: Path | str = "config/run.yaml",
) -> dict[str, Any]:
    """Page 2 (Trends & Drift): daily policy rates by bot_version and va_id + drift alarms."""
    db = Path(db_path)
    if not _has_tables(db, ("reports", "results", "alerts")):
        return {
            "dates": [],
            "policies": [],
            "bot_versions": [],
            "va_ids": [],
            "by_bot_version": [],
            "by_va_id": [],
            "drift_findings": [],
            "persisted_drift_alerts": [],
        }
    aggregates = compute_daily_aggregates(db)
    cfg = load_drift_config(config_path)
    findings = detect_drift(aggregates, config=cfg)

    by_bot = [
        {
            "date": d,
            "bot_version": gv,
            "policy_id": pid,
            "n_calls": n,
            "n_violations": v,
            "rate": round(v / n, 4) if n > 0 else 0.0,
        }
        for (d, gv, pid), (n, v) in sorted(rollup_aggregates(aggregates, "bot_version").items())
    ]
    by_va = [
        {
            "date": d,
            "va_id": gv,
            "policy_id": pid,
            "n_calls": n,
            "n_violations": v,
            "rate": round(v / n, 4) if n > 0 else 0.0,
        }
        for (d, gv, pid), (n, v) in sorted(rollup_aggregates(aggregates, "va_id").items())
    ]

    conn = _open_readonly(db)
    try:
        alert_rows = conn.execute(
            "SELECT alert_id, policy_id, va_id, bot_version, raised_at, message "
            "FROM alerts WHERE kind = 'drift' ORDER BY raised_at ASC, alert_id ASC"
        ).fetchall()
    finally:
        conn.close()

    return {
        "dates": sorted({a.date for a in aggregates}),
        "policies": sorted({a.policy_id for a in aggregates}),
        "bot_versions": sorted({a.bot_version for a in aggregates}),
        "va_ids": sorted({a.va_id for a in aggregates}),
        "by_bot_version": by_bot,
        "by_va_id": by_va,
        "drift_findings": [asdict(f) for f in findings],
        "persisted_drift_alerts": [dict(r) for r in alert_rows],
    }


def list_call_summaries(
    db_path: Path | str = "out/vaudit.db",
    *,
    verdict: str | None = None,
    policy_id: str | None = None,
    search: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """List audited calls for the Call Drill-Down selector."""
    if not _has_tables(db_path, ("reports", "results")):
        return []
    conn = _open_readonly(db_path)
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if verdict:
            clauses.append("r.verdict = ?")
            params.append(verdict)
        if search:
            clauses.append("(r.call_id LIKE ? OR r.va_id LIKE ?)")
            pat = f"%{search}%"
            params.extend([pat, pat])
        if policy_id:
            clauses.append(
                "EXISTS (SELECT 1 FROM results res WHERE res.call_id = r.call_id "
                "AND res.catalogue_version = r.catalogue_version "
                "AND res.policy_id = ? AND res.status = 'violation')"
            )
            params.append(policy_id)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT r.call_id, r.verdict, r.review_priority, r.va_id,
                   r.bot_version, r.language, r.call_date
            FROM reports r
            {where_sql}
            ORDER BY r.call_date DESC, r.call_id ASC
            LIMIT ?
        """
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
    finally:
        conn.close()

    return [dict(r) for r in rows]


def _find_call_record(call_id: str, data_dir: Path | str | None) -> CallRecord | None:
    if data_dir is None:
        return None
    root = Path(data_dir)
    if not root.exists():
        return None

    candidate_dirs = [root]
    for sub in ("stream", "golden", "dev", "heldout"):
        sub_path = root / sub
        if sub_path.is_dir():
            candidate_dirs.append(sub_path)

    for folder in candidate_dirs:
        direct_json = folder / f"{call_id}.json"
        if direct_json.is_file():
            return CallRecord.model_validate_json(direct_json.read_text(encoding="utf-8"))

        for jsonl_path in sorted(folder.glob("*.jsonl")):
            if jsonl_path.name in {"labels.jsonl", "stream_labels.jsonl"}:
                continue
            for line in jsonl_path.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped or call_id not in stripped:
                    continue
                try:
                    rec = CallRecord.model_validate_json(stripped)
                except Exception:
                    continue
                if rec.call_id == call_id:
                    return rec
    return None


def _lookup_customer_name(
    customer_id: str,
    data_dir: Path | str | None,
    db_path: Path | str | None = None,
) -> str | None:
    if not customer_id:
        return None
    candidates: list[Path] = []
    if data_dir is not None:
        root = Path(data_dir)
        candidates.extend(
            [
                root / "sources.db",
                root.parent / "sources.db",
                root / "sources.json",
                root / "golden" / "sources.json",
            ]
        )
    if db_path is not None:
        out_root = Path(db_path).parent
        candidates.extend(
            [
                out_root / "sources.db",
                out_root.parent / "data" / "sources.db",
                out_root.parent / "sources.db",
                out_root / "sources.json",
                out_root.parent / "data" / "sources.json",
            ]
        )
    return lookup_customer_name_from_paths(customer_id, candidates)


def _infer_customer_name_from_evidence(call_record: CallRecord, report: Report) -> str | None:
    """Recover customer name in-memory when raw CallRecord is present without sources.db."""
    turns_by_id = {turn.turn_id: turn.text for turn in call_record.turns}
    for res in report.results:
        for ev in res.evidence:
            if "<CUSTOMER>" not in ev.quote:
                continue
            raw_turn = turns_by_id.get(ev.turn_id)
            if not raw_turn:
                continue
            masked_struct, _ = mask_text(raw_turn)
            parts = [re.escape(part) for part in ev.quote.split("<CUSTOMER>")]
            pattern = re.compile("^" + "(.+?)".join(parts) + "$")
            match = pattern.match(masked_struct)
            if match:
                candidate = match.group(1).strip(" ,.!?")
                if candidate and "<" not in candidate:
                    return candidate
    return None


def load_call_drilldown(
    db_path: Path | str,
    call_id: str,
    *,
    data_dir: Path | str | None = None,
) -> dict[str, Any] | None:
    """Page 3 (Call Drill-Down): masked transcript, evidence highlights, and check results."""
    if not _has_tables(db_path, ("reports",)):
        return None
    conn = _open_readonly(db_path)
    try:
        row = conn.execute(
            "SELECT report FROM reports WHERE call_id = ? ORDER BY created_at DESC LIMIT 1",
            (call_id,),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return None

    report = Report.model_validate_json(row["report"])
    customer_id = str(report.meta.get("customer_id", ""))
    customer_name = _lookup_customer_name(customer_id, data_dir, db_path=db_path)
    call_record = _find_call_record(call_id, data_dir)
    if customer_name is None and call_record is not None:
        customer_name = _infer_customer_name_from_evidence(call_record, report)

    evidence_by_turn: dict[int, list[dict[str, Any]]] = defaultdict(list)
    masked_results: list[dict[str, Any]] = []
    mask_map: dict[str, str] = {}

    for res in report.results:
        if res.status in {CheckStatus.NOT_APPLICABLE, CheckStatus.NOT_IMPLEMENTED}:
            continue
        reason_masked, mask_map = mask_text(
            res.reason, customer_name=customer_name, mask_map=mask_map
        )
        ev_items: list[dict[str, Any]] = []
        for ev in res.evidence:
            quote_masked, mask_map = mask_text(
                ev.quote, customer_name=customer_name, mask_map=mask_map
            )
            ev_items.append(
                {
                    "turn_id": ev.turn_id,
                    "start_s": ev.start_s,
                    "end_s": ev.end_s,
                    "quote_masked": quote_masked,
                }
            )
            evidence_by_turn[ev.turn_id].append(
                {
                    "policy_id": res.policy_id,
                    "status": res.status.value,
                    "severity": res.severity.value,
                    "quote_masked": quote_masked,
                    "start_s": ev.start_s,
                    "end_s": ev.end_s,
                }
            )
        masked_results.append(
            {
                "policy_id": res.policy_id,
                "check_type": res.check_type,
                "severity": res.severity.value,
                "status": res.status.value,
                "confidence": res.confidence,
                "detector": res.detector,
                "reason_masked": reason_masked,
                "evidence": ev_items,
            }
        )

    transcript_turns: list[dict[str, Any]] = []
    if call_record is not None:
        for turn in call_record.turns:
            text_masked, mask_map = mask_text(
                turn.text, customer_name=customer_name, mask_map=mask_map
            )
            highlights = evidence_by_turn.get(turn.turn_id, [])
            transcript_turns.append(
                {
                    "turn_id": turn.turn_id,
                    "speaker": turn.speaker.value,
                    "start_s": turn.start_s,
                    "end_s": turn.end_s,
                    "lang": turn.lang,
                    "asr_conf": turn.asr_conf,
                    "text_masked": text_masked,
                    "is_evidence": bool(highlights),
                    "highlighted_policies": sorted({h["policy_id"] for h in highlights}),
                }
            )
    else:
        for turn_id in sorted(evidence_by_turn):
            highlights = evidence_by_turn[turn_id]
            transcript_turns.append(
                {
                    "turn_id": turn_id,
                    "speaker": "evidence",
                    "start_s": min(h["start_s"] for h in highlights),
                    "end_s": max(h["end_s"] for h in highlights),
                    "lang": str(report.meta.get("language", "")),
                    "asr_conf": None,
                    "text_masked": " | ".join(dict.fromkeys(h["quote_masked"] for h in highlights)),
                    "is_evidence": True,
                    "highlighted_policies": sorted({h["policy_id"] for h in highlights}),
                }
            )

    markdown_masked, _ = mask_text(
        render_markdown(report, customer_name=customer_name),
        customer_name=customer_name,
        mask_map=mask_map,
    )

    return {
        "call_id": report.call_id,
        "report_id": report.report_id,
        "verdict": report.verdict.value,
        "review_required": report.review_required,
        "review_priority": report.review_priority.value if report.review_priority else None,
        "counts": dict(report.counts),
        "category_scores": dict(report.category_scores),
        "meta": dict(report.meta),
        "transcript_source": "call_record" if call_record is not None else "evidence_only",
        "turns": transcript_turns,
        "results": masked_results,
        "markdown_report": markdown_masked,
    }


def load_review_queue(
    db_path: Path | str = "out/vaudit.db",
    *,
    status: str | None = None,
    priority: str | None = None,
) -> list[dict[str, Any]]:
    """Page 4 (Review Queue): prioritized S1/needs-review and QA sample items."""
    if not _has_tables(db_path, ("review_queue", "reports")):
        return []
    conn = _open_readonly(db_path)
    try:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("q.status = ?")
            params.append(status)
        if priority:
            clauses.append("q.priority = ?")
            params.append(priority)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT q.call_id, q.priority, q.reasons, q.status, q.label,
                   r.verdict, r.va_id, r.bot_version, r.language, r.call_date
            FROM review_queue q
            LEFT JOIN reports r ON q.call_id = r.call_id
            {where_sql}
            ORDER BY q.priority ASC, q.call_id ASC
            """,
            params,
        ).fetchall()
    finally:
        conn.close()

    items: list[dict[str, Any]] = []
    for r in rows:
        raw_label = r["label"]
        items.append(
            {
                "call_id": str(r["call_id"]),
                "priority": str(r["priority"]),
                "reasons": json.loads(r["reasons"]),
                "status": str(r["status"]),
                "reviewer_label": json.loads(raw_label) if raw_label is not None else None,
                "verdict": str(r["verdict"]) if r["verdict"] is not None else "",
                "va_id": str(r["va_id"]) if r["va_id"] is not None else "",
                "bot_version": str(r["bot_version"]) if r["bot_version"] is not None else "",
                "language": str(r["language"]) if r["language"] is not None else "",
                "call_date": str(r["call_date"]) if r["call_date"] is not None else "",
            }
        )
    return items


def load_benchmark_data(bench_path: Path | str = "out/bench/bench.json") -> dict[str, Any]:
    """Page 5 (Benchmarks): per-policy P/R/F1, calibration, and language slices."""
    headline = load_bench_headline(bench_path)
    if headline is None:
        return {"available": False, "path": str(bench_path)}

    per_policy_rows: list[dict[str, Any]] = []
    for pid in sorted(headline.per_policy):
        entry = headline.per_policy[pid]
        per_policy_rows.append(
            {
                "policy_id": pid,
                "support": int(entry.get("support", 0)),
                "tp": int(entry.get("tp", 0)),
                "fp": int(entry.get("fp", 0)),
                "fn": int(entry.get("fn", 0)),
                "precision": float(entry.get("precision", 0.0)),
                "recall": float(entry.get("recall", 0.0)),
                "f1": float(entry.get("f1", 0.0)),
                "evidence_accuracy": (
                    entry.get("evidence_accuracy")
                    if entry.get("evidence_accuracy") is not None
                    else entry.get("evidence_overlap_accuracy")
                ),
            }
        )

    lang_rows: list[dict[str, Any]] = []
    for lang in sorted(headline.language_slices):
        entry = headline.language_slices[lang]
        lang_rows.append({"language": lang, **entry})

    return {
        "available": True,
        "path": str(headline.path),
        "split": headline.split,
        "macro_f1": headline.macro_f1,
        "s1_j_recall": headline.s1_j_recall,
        "j2_passed": headline.j2_passed,
        "ece": headline.ece,
        "per_policy": per_policy_rows,
        "calibration_bins": headline.calibration_bins,
        "language_slices": lang_rows,
        "throughput": headline.throughput,
        "cost": headline.cost,
        "verdict_confusion": (
            headline.raw.get("verdict_confusion")
            or headline.raw.get("verdict_confusion_matrix")
            or {}
        ),
    }


__all__ = [
    "list_call_summaries",
    "load_benchmark_data",
    "load_call_drilldown",
    "load_overview_data",
    "load_review_queue",
    "load_trends_and_drift_data",
]
