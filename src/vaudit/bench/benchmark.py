"""Benchmark evaluation harness for VAudit (WS7.3, spec §13.3 & §14)."""

from __future__ import annotations

import datetime as dt
import json
import math
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from vaudit.catalogue.loader import Catalogue, load_catalogue
from vaudit.checks.registry import get_check
from vaudit.contracts.models import (
    CheckResult,
    CheckStatus,
    Policy,
    PolicyStatus,
    Report,
    Severity,
    Verdict,
)
from vaudit.pipeline.runner import register_builtin_checks, run_pipeline_sync

_VERDICT_ORDER: tuple[str, ...] = (
    Verdict.PASS.value,
    Verdict.PASS_WITH_FINDINGS.value,
    Verdict.NEEDS_REVIEW.value,
    Verdict.FAIL.value,
)
_KNOWN_LANGUAGES: tuple[str, ...] = ("en", "hi-en", "hi")


def _policy_class(policy: Policy) -> str:
    ptype = policy.type.upper()
    if "J" in ptype:
        return "J"
    if ptype == "D":
        return "D"
    return "H"


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 4)
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return round(sorted_vals[lo], 4)
    frac = rank - lo
    val = sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac
    return round(val, 4)


def _prf1(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    precision = tp / (tp + fp) if (tp + fp) > 0 else (1.0 if fn == 0 else 0.0)
    recall = tp / (tp + fn) if (tp + fn) > 0 else (1.0 if fp == 0 else 0.0)
    f1 = (
        (2.0 * precision * recall / (precision + recall))
        if (precision + recall) > 0
        else (1.0 if tp == 0 and fp == 0 and fn == 0 else 0.0)
    )
    return round(precision, 4), round(recall, 4), round(f1, 4)


def _derive_actual_verdict(violated_policies: set[str], catalogue: Catalogue) -> str:
    has_s1_s2 = False
    has_s3 = False
    for pid in violated_policies:
        try:
            sev = catalogue.by_id(pid).severity
        except KeyError:
            continue
        if sev in {Severity.S1, Severity.S2}:
            has_s1_s2 = True
        elif sev == Severity.S3:
            has_s3 = True
    if has_s1_s2:
        return Verdict.FAIL.value
    if "I3" in violated_policies:
        return Verdict.NEEDS_REVIEW.value
    if has_s3:
        return Verdict.PASS_WITH_FINDINGS.value
    return Verdict.PASS.value


def _resolve_sources(
    data_root: Path,
    split_dir: Path,
    sources_path: Path | str | None,
) -> Path | None:
    if sources_path is not None:
        return Path(sources_path)
    for candidate in (
        split_dir / "sources.json",
        split_dir / "sources.db",
        data_root / "sources.db",
        data_root / "sources.json",
    ):
        if candidate.is_file():
            return candidate
    return None


def _load_labels(labels_path: Path) -> dict[str, dict[str, Any]]:
    labels_by_call: dict[str, dict[str, Any]] = {}
    for line in labels_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        row = json.loads(stripped)
        labels_by_call[str(row["call_id"])] = row
    return labels_by_call


def _extract_gt_turn_ids(label_row: dict[str, Any]) -> dict[str, set[int]]:
    out: dict[str, set[int]] = {}
    for entry in label_row.get("labels", []):
        pid = str(entry.get("policy_id", ""))
        if not pid:
            continue
        tids = {int(tid) for tid in entry.get("turn_ids", [])}
        out.setdefault(pid, set()).update(tids)
    return out


def _compute_calibration(
    samples: list[tuple[float, int]],
) -> dict[str, Any]:
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(10)]
    for conf, y_true in samples:
        idx = min(9, max(0, int(conf * 10.0)))
        buckets[idx].append((conf, y_true))

    total = len(samples)
    ece = 0.0
    bins: list[dict[str, Any]] = []
    for idx, bucket in enumerate(buckets):
        low = round(idx * 0.1, 1)
        high = round((idx + 1) * 0.1, 1)
        count = len(bucket)
        if count > 0:
            avg_conf = sum(c for c, _ in bucket) / count
            emp_rate = sum(y for _, y in bucket) / count
            ece += (count / total) * abs(emp_rate - avg_conf)
            bins.append(
                {
                    "bin": idx,
                    "range": [low, high],
                    "count": count,
                    "avg_confidence": round(avg_conf, 4),
                    "empirical_rate": round(emp_rate, 4),
                }
            )
        else:
            bins.append(
                {
                    "bin": idx,
                    "range": [low, high],
                    "count": 0,
                    "avg_confidence": None,
                    "empirical_rate": None,
                }
            )
    return {
        "count": total,
        "ece": round(ece, 4),
        "bins": bins,
    }


def _active_policies(
    catalogue: Catalogue,
    pairs: list[tuple[Report, dict[str, Any]]],
) -> list[Policy]:
    register_builtin_checks()
    labelled_pids: set[str] = set()
    for _, lbl in pairs:
        labelled_pids.update(str(p) for p in lbl.get("violated_policies", []))

    active: list[Policy] = []
    for policy in catalogue.policies:
        if policy.status == PolicyStatus.PLANNED and policy.id not in labelled_pids:
            continue
        if get_check(policy.id) is not None or policy.id in labelled_pids:
            active.append(policy)
    return active


def _compute_policy_metrics(
    pairs: list[tuple[Report, dict[str, Any]]],
    policies: list[Policy],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], float | None]:
    counts: dict[str, dict[str, int]] = {
        p.id: {"tp": 0, "fp": 0, "fn": 0, "tn": 0, "ev_total": 0, "ev_hit": 0}
        for p in policies
    }

    for rep, lbl in pairs:
        gt_violated = {str(p) for p in lbl.get("violated_policies", [])}
        gt_turns = _extract_gt_turn_ids(lbl)
        res_by_pid: dict[str, CheckResult] = {r.policy_id: r for r in rep.results}

        for policy in policies:
            pid = policy.id
            res = res_by_pid.get(pid)
            actual_pos = pid in gt_violated
            pred_pos = res is not None and res.status == CheckStatus.VIOLATION
            bucket = counts[pid]
            if actual_pos and pred_pos:
                bucket["tp"] += 1
                expected_turns = gt_turns.get(pid, set())
                if expected_turns and res is not None:
                    bucket["ev_total"] += 1
                    pred_turns = {ev.turn_id for ev in res.evidence}
                    if pred_turns & expected_turns:
                        bucket["ev_hit"] += 1
            elif not actual_pos and pred_pos:
                bucket["fp"] += 1
            elif actual_pos and not pred_pos:
                bucket["fn"] += 1
            else:
                bucket["tn"] += 1

    per_policy: dict[str, dict[str, Any]] = {}
    class_totals: dict[str, dict[str, int]] = {
        "H": {"tp": 0, "fp": 0, "fn": 0, "support": 0},
        "D": {"tp": 0, "fp": 0, "fn": 0, "support": 0},
        "J": {"tp": 0, "fp": 0, "fn": 0, "support": 0},
    }
    overall_ev_total = 0
    overall_ev_hit = 0

    for policy in policies:
        pid = policy.id
        b = counts[pid]
        pclass = _policy_class(policy)
        support = b["tp"] + b["fn"]
        prec, rec, f1 = _prf1(b["tp"], b["fp"], b["fn"])
        ev_acc = (
            round(b["ev_hit"] / b["ev_total"], 4) if b["ev_total"] > 0 else None
        )
        per_policy[pid] = {
            "policy_id": pid,
            "name": policy.name,
            "class": pclass,
            "severity": policy.severity.value,
            "support": support,
            "tp": b["tp"],
            "fp": b["fp"],
            "fn": b["fn"],
            "tn": b["tn"],
            "precision": prec,
            "recall": rec,
            "f1": f1,
            "evidence_overlap_accuracy": ev_acc,
            "evidence_overlap_checked": b["ev_total"],
        }
        ct = class_totals[pclass]
        ct["tp"] += b["tp"]
        ct["fp"] += b["fp"]
        ct["fn"] += b["fn"]
        ct["support"] += support
        overall_ev_total += b["ev_total"]
        overall_ev_hit += b["ev_hit"]

    per_class: dict[str, dict[str, Any]] = {}
    for pclass, ct in class_totals.items():
        prec, rec, f1 = _prf1(ct["tp"], ct["fp"], ct["fn"])
        per_class[pclass] = {
            "support": ct["support"],
            "tp": ct["tp"],
            "fp": ct["fp"],
            "fn": ct["fn"],
            "precision": prec,
            "recall": rec,
            "f1": f1,
        }

    overall_ev_acc = (
        round(overall_ev_hit / overall_ev_total, 4) if overall_ev_total > 0 else None
    )
    return per_policy, per_class, overall_ev_acc


def _compute_verdict_confusion(
    pairs: list[tuple[Report, dict[str, Any]]],
    catalogue: Catalogue,
) -> tuple[dict[str, dict[str, int]], float]:
    matrix: dict[str, dict[str, int]] = {
        actual: {pred: 0 for pred in _VERDICT_ORDER} for actual in _VERDICT_ORDER
    }
    correct = 0
    for rep, lbl in pairs:
        actual = _derive_actual_verdict(
            {str(p) for p in lbl.get("violated_policies", [])},
            catalogue,
        )
        pred = rep.verdict.value
        matrix.setdefault(actual, {p: 0 for p in _VERDICT_ORDER})
        matrix[actual][pred] = matrix[actual].get(pred, 0) + 1
        if actual == pred:
            correct += 1
    accuracy = round(correct / len(pairs), 4) if pairs else 1.0
    return matrix, accuracy


def _compute_stage_latencies(reports: list[Report]) -> dict[str, dict[str, float]]:
    by_stage: dict[str, list[float]] = defaultdict(list)
    for rep in reports:
        for stage, val in rep.timings_ms.items():
            if val is not None:
                by_stage[stage].append(float(val))
    out: dict[str, dict[str, float]] = {}
    for stage in sorted(by_stage):
        vals = sorted(by_stage[stage])
        out[stage] = {
            "p50_ms": _percentile(vals, 50.0),
            "p95_ms": _percentile(vals, 95.0),
            "p99_ms": _percentile(vals, 99.0),
            "mean_ms": round(sum(vals) / len(vals), 4),
        }
    return out


def _render_bench_markdown(result: dict[str, Any]) -> str:
    gates = result["gates"]
    lines: list[str] = [
        f"# VAudit Benchmark Report (`{result['split']}`)",
        "",
        "## Headline & Gates",
        "",
        f"- **Generated at:** {result['generated_at']}",
        f"- **Catalogue:** v{result['catalogue_version']} (`{result['catalogue_sha256'][:12]}`)",
        f"- **Judge:** {result['judge']['provider']} (`{result['judge']['model']}`)",
        f"- **Calls evaluated:** {result['n_evaluated']} / {result['n_reports']} reports",
        f"- **Throughput:** {result['throughput_cps']:.2f} calls/s",
        f"- **Verdict accuracy:** {result['verdict_accuracy']:.4f}",
        (
            f"- **Evidence overlap accuracy:** "
            f"{result['evidence_overlap_accuracy']:.4f}"
            if result["evidence_overlap_accuracy"] is not None
            else "- **Evidence overlap accuracy:** n/a"
        ),
        (
            f"- **Gate J2 (S1 J-policy recall >= {gates['j2_s1_recall_target']:.2f}):** "
            f"`{'PASS' if gates['j2_passed'] else 'FAIL'}` "
            f"(actual={gates['j2_s1_recall_actual']:.4f})"
        ),
        "",
        "## Class Summary",
        "",
        "| Class | Support | TP | FP | FN | Precision | Recall | F1 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for cls in ("H", "D", "J"):
        m = result["per_class"][cls]
        lines.append(
            f"| {cls} | {m['support']} | {m['tp']} | {m['fp']} | {m['fn']} | "
            f"{m['precision']:.4f} | {m['recall']:.4f} | {m['f1']:.4f} |"
        )

    lines.extend(
        [
            "",
            "## Per-Policy Metrics",
            "",
            "| Policy | Class | Sev | Support | TP | FP | FN | "
            "Precision | Recall | F1 | Ev Overlap |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for pid, m in result["per_policy"].items():
        ev_str = (
            f"{m['evidence_overlap_accuracy']:.4f}"
            if m["evidence_overlap_accuracy"] is not None
            else "n/a"
        )
        lines.append(
            f"| {pid} | {m['class']} | {m['severity']} | {m['support']} | "
            f"{m['tp']} | {m['fp']} | {m['fn']} | "
            f"{m['precision']:.4f} | {m['recall']:.4f} | {m['f1']:.4f} | {ev_str} |"
        )

    lines.extend(
        [
            "",
            "## Verdict Confusion Matrix (Actual \\ Predicted)",
            "",
            "| Actual \\ Pred | pass | pass_with_findings | needs_review | fail |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    cm = result["verdict_confusion_matrix"]
    for actual in _VERDICT_ORDER:
        row = cm[actual]
        lines.append(
            f"| {actual} | {row['pass']} | {row['pass_with_findings']} | "
            f"{row['needs_review']} | {row['fail']} |"
        )

    lines.extend(
        [
            "",
            "## Language Slices (J4)",
            "",
            "| Language | Calls | Micro P | Micro R | Micro F1 | Verdict Acc | Gap to Best F1 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for lang, info in result["language_slices"].items():
        gap_str = (
            f"{info['gap_to_best_f1']:.4f}"
            if info["gap_to_best_f1"] is not None
            else "n/a"
        )
        lines.append(
            f"| {lang} | {info['n_calls']} | {info['micro_precision']:.4f} | "
            f"{info['micro_recall']:.4f} | {info['micro_f1']:.4f} | "
            f"{info['verdict_accuracy']:.4f} | {gap_str} |"
        )

    cal = result["calibration"]["overall"]
    lines.extend(
        [
            "",
            f"## J-Check Calibration (ECE={cal['ece']:.4f}, n={cal['count']})",
            "",
            "| Bin | Range | Count | Avg Conf | Empirical Positive Rate |",
            "|---:|---|---:|---:|---:|",
        ]
    )
    for b in cal["bins"]:
        avg_s = f"{b['avg_confidence']:.4f}" if b["avg_confidence"] is not None else "n/a"
        emp_s = f"{b['empirical_rate']:.4f}" if b["empirical_rate"] is not None else "n/a"
        lines.append(
            f"| {b['bin']} | [{b['range'][0]:.1f}, {b['range'][1]:.1f}] | "
            f"{b['count']} | {avg_s} | {emp_s} |"
        )

    lines.extend(
        [
            "",
            "## Stage Latencies (ms)",
            "",
            "| Stage | p50 | p95 | p99 | Mean |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for stage, lat in result["stage_latencies_ms"].items():
        lines.append(
            f"| {stage} | {lat['p50_ms']:.3f} | {lat['p95_ms']:.3f} | "
            f"{lat['p99_ms']:.3f} | {lat['mean_ms']:.3f} |"
        )
    lines.append("")
    return "\n".join(lines)


def run_benchmark(
    split: str = "heldout",
    *,
    data_dir: Path | str = "data",
    out_dir: Path | str = "out/bench",
    catalogue_path: Path | str = "config/catalogue.yaml",
    sources_path: Path | str | None = None,
    judge: str = "stub",
    workers: int = 8,
    s1_recall_target: float = 0.90,
) -> dict[str, Any]:
    """Run VAudit pipeline on a labeled split and write bench.json + bench.md."""
    if split not in {"dev", "heldout"}:
        raise ValueError(f"split must be 'dev' or 'heldout', got {split!r}")

    data_root = Path(data_dir)
    split_dir = data_root / split
    labels_path = split_dir / "labels.jsonl"
    if not split_dir.is_dir():
        raise FileNotFoundError(f"Split directory not found: {split_dir}")
    if not labels_path.is_file():
        raise FileNotFoundError(f"Labels file not found: {labels_path}")

    resolved_sources = _resolve_sources(data_root, split_dir, sources_path)
    catalogue = load_catalogue(catalogue_path)
    labels_by_call = _load_labels(labels_path)

    with tempfile.TemporaryDirectory(prefix=f"vaudit_bench_{split}_") as tmp_dir:
        manifest, reports = run_pipeline_sync(
            input_path=split_dir,
            out_dir=tmp_dir,
            catalogue_path=catalogue_path,
            judge=judge,
            workers=workers,
            sources_path=resolved_sources,
            markdown_mode="none",
        )

    pairs: list[tuple[Report, dict[str, Any]]] = [
        (rep, labels_by_call[rep.call_id])
        for rep in reports
        if rep.call_id in labels_by_call
    ]
    policies = _active_policies(catalogue, pairs)
    per_policy, per_class, overall_ev_acc = _compute_policy_metrics(pairs, policies)
    confusion, verdict_acc = _compute_verdict_confusion(pairs, catalogue)

    # S1 J-policy recall (J2 gate)
    s1_j_tp = 0
    s1_j_fn = 0
    s1_j_policies: list[str] = []
    for p in policies:
        if _policy_class(p) == "J" and p.severity == Severity.S1:
            s1_j_policies.append(p.id)
            s1_j_tp += per_policy[p.id]["tp"]
            s1_j_fn += per_policy[p.id]["fn"]
    s1_j_recall = (
        round(s1_j_tp / (s1_j_tp + s1_j_fn), 4)
        if (s1_j_tp + s1_j_fn) > 0
        else 1.0
    )

    # Language slices (J4)
    lang_groups: dict[str, list[tuple[Report, dict[str, Any]]]] = defaultdict(list)
    for rep, lbl in pairs:
        lang = str(rep.meta.get("language") or lbl.get("language") or "unknown")
        lang_groups[lang].append((rep, lbl))

    all_langs = list(_KNOWN_LANGUAGES) + sorted(
        k for k in lang_groups if k not in _KNOWN_LANGUAGES
    )
    language_slices: dict[str, dict[str, Any]] = {}
    best_micro_f1 = 0.0
    best_lang: str | None = None
    for lang in all_langs:
        lang_pairs = lang_groups.get(lang, [])
        if not lang_pairs:
            language_slices[lang] = {
                "n_calls": 0,
                "micro_precision": 0.0,
                "micro_recall": 0.0,
                "micro_f1": 0.0,
                "verdict_accuracy": 0.0,
                "gap_to_best_f1": None,
                "per_policy": {},
            }
            continue
        lp_policy, _, _ = _compute_policy_metrics(lang_pairs, policies)
        _, lang_verdict_acc = _compute_verdict_confusion(lang_pairs, catalogue)
        tot_tp = sum(m["tp"] for m in lp_policy.values())
        tot_fp = sum(m["fp"] for m in lp_policy.values())
        tot_fn = sum(m["fn"] for m in lp_policy.values())
        mp, mr, mf1 = _prf1(tot_tp, tot_fp, tot_fn)
        if mf1 >= best_micro_f1:
            best_micro_f1 = mf1
            best_lang = lang
        language_slices[lang] = {
            "n_calls": len(lang_pairs),
            "micro_precision": mp,
            "micro_recall": mr,
            "micro_f1": mf1,
            "verdict_accuracy": lang_verdict_acc,
            "gap_to_best_f1": 0.0,
            "per_policy": lp_policy,
        }
    for lang, info in language_slices.items():
        if info["n_calls"] > 0:
            info["gap_to_best_f1"] = round(best_micro_f1 - float(info["micro_f1"]), 4)

    # 10-bin calibration & ECE for J checks (J3)
    j_policy_ids = {p.id for p in policies if _policy_class(p) == "J"}
    overall_cal_samples: list[tuple[float, int]] = []
    per_policy_cal_samples: dict[str, list[tuple[float, int]]] = defaultdict(list)
    evaluated_j_statuses = {
        CheckStatus.PASS,
        CheckStatus.VIOLATION,
        CheckStatus.NEEDS_REVIEW,
    }
    for rep, lbl in pairs:
        gt_violated = {str(p) for p in lbl.get("violated_policies", [])}
        for res in rep.results:
            if res.policy_id in j_policy_ids and res.status in evaluated_j_statuses:
                sample = (float(res.confidence), 1 if res.policy_id in gt_violated else 0)
                overall_cal_samples.append(sample)
                per_policy_cal_samples[res.policy_id].append(sample)

    calibration = {
        "overall": _compute_calibration(overall_cal_samples),
        "per_policy": {
            pid: _compute_calibration(per_policy_cal_samples.get(pid, []))
            for pid in sorted(j_policy_ids)
        },
    }

    stage_latencies = _compute_stage_latencies(reports)
    verdict_counts = dict(Counter(rep.verdict.value for rep in reports))

    result: dict[str, Any] = {
        "schema_version": "1.0",
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "split": split,
        "catalogue_version": catalogue.version,
        "catalogue_sha256": catalogue.sha256,
        "judge": {
            "provider": manifest.judge.provider,
            "model": manifest.judge.model,
        },
        "n_labels": len(labels_by_call),
        "n_reports": len(reports),
        "n_evaluated": len(pairs),
        "throughput_cps": manifest.throughput_cps,
        "verdict_counts": verdict_counts,
        "verdict_accuracy": verdict_acc,
        "evidence_overlap_accuracy": overall_ev_acc,
        "per_class": per_class,
        "per_policy": per_policy,
        "verdict_confusion_matrix": confusion,
        "best_language": best_lang,
        "language_slices": language_slices,
        "calibration": calibration,
        "stage_latencies_ms": stage_latencies,
        "gates": {
            "j2_s1_policies": sorted(s1_j_policies),
            "j2_s1_recall_target": s1_recall_target,
            "j2_s1_recall_actual": s1_j_recall,
            "j2_tp": s1_j_tp,
            "j2_fn": s1_j_fn,
            "j2_passed": s1_j_recall >= s1_recall_target,
        },
    }

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    (out_path / "bench.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (out_path / "bench.md").write_text(
        _render_bench_markdown(result),
        encoding="utf-8",
    )
    return result
