"""Throughput and multi-process scalability loadtest for VAudit (WS7.5, spec §14)."""

from __future__ import annotations

import datetime as dt
import json
import math
import resource
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from vaudit.pipeline.runner import run_pipeline_sync
from vaudit.synth.entities import generate_entities, write_sources_db
from vaudit.synth.generator import _generate_benchmark_split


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
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 4)


def _run_shard(
    args: tuple[str, str, str, str, int, int],
) -> tuple[int, int, int, dict[str, list[float]], int]:
    shard_dir, out_dir, catalogue_path, sources_db, workers, seed = args
    manifest, reports = run_pipeline_sync(
        input_path=shard_dir,
        out_dir=out_dir,
        catalogue_path=catalogue_path,
        judge="stub",
        workers=workers,
        sources_path=sources_db,
        seed=seed,
        qa_sample_rate=0.01,
        markdown_mode="none",
    )
    timings: dict[str, list[float]] = defaultdict(list)
    for rep in reports:
        for stage, val in rep.timings_ms.items():
            if val is not None:
                timings[stage].append(float(val))
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return (
        manifest.n_ingested,
        manifest.n_reports,
        manifest.n_dlq,
        dict(timings),
        int(rss_kb),
    )


def run_loadtest(
    calls: int = 100_000,
    procs: int = 1,
    *,
    out_path: Path | str = "out/bench/throughput.json",
    catalogue_path: Path | str = "config/catalogue.yaml",
    workers: int = 8,
    seed: int = 42,
    pool_size: int = 200,
) -> dict[str, Any]:
    """Run an N-call throughput load test across K processes and write throughput.json."""
    if calls < 1:
        raise ValueError(f"calls must be >= 1, got {calls}")
    if procs < 1:
        raise ValueError(f"procs must be >= 1, got {procs}")
    if workers < 1:
        raise ValueError(f"workers must be >= 1, got {workers}")

    effective_pool = min(calls, max(1, pool_size))
    t_setup0 = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="vaudit_loadtest_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        store = generate_entities(seed=seed, n_customers=max(200, effective_pool))
        sources_db = tmp_root / "sources.db"
        write_sources_db(store, sources_db)

        _generate_benchmark_split(
            "pool",
            "PLT",
            effective_pool,
            "bank_A",
            tmp_root,
            store,
            seed=seed + 101,
        )
        pool_records = [
            json.loads(line)
            for line in (tmp_root / "pool" / "calls.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
            if line.strip()
        ]

        shard_args: list[tuple[str, str, str, str, int, int]] = []
        base_per_proc = calls // procs
        rem = calls % procs
        global_idx = 0

        for p_idx in range(procs):
            n_shard = base_per_proc + (1 if p_idx < rem else 0)
            if n_shard == 0:
                continue
            shard_in = tmp_root / f"shard_{p_idx}" / "in"
            shard_out = tmp_root / f"shard_{p_idx}" / "out"
            shard_in.mkdir(parents=True, exist_ok=True)
            lines: list[str] = []
            for _ in range(n_shard):
                template = dict(pool_records[global_idx % len(pool_records)])
                global_idx += 1
                template["call_id"] = f"LT-{global_idx:07d}"
                lines.append(json.dumps(template, ensure_ascii=False))
            (shard_in / "calls.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            shard_args.append(
                (
                    str(shard_in),
                    str(shard_out),
                    str(catalogue_path),
                    str(sources_db),
                    workers,
                    seed + p_idx,
                )
            )

        setup_s = round(time.perf_counter() - t_setup0, 3)

        t_run0 = time.perf_counter()
        if len(shard_args) == 1:
            shard_results = [_run_shard(shard_args[0])]
        else:
            with ProcessPoolExecutor(max_workers=len(shard_args)) as pool:
                shard_results = list(pool.map(_run_shard, shard_args))
        elapsed_s = max(time.perf_counter() - t_run0, 1e-6)

    total_ingested = sum(r[0] for r in shard_results)
    total_reports = sum(r[1] for r in shard_results)
    total_dlq = sum(r[2] for r in shard_results)

    merged_timings: dict[str, list[float]] = defaultdict(list)
    worker_rss_kbs: list[int] = []
    for _, _, _, shard_timings, rss_kb in shard_results:
        worker_rss_kbs.append(rss_kb)
        for stage, vals in shard_timings.items():
            merged_timings[stage].extend(vals)

    stage_latencies_ms: dict[str, dict[str, float]] = {}
    for stage in sorted(merged_timings):
        vals = sorted(merged_timings[stage])
        stage_latencies_ms[stage] = {
            "p50_ms": _percentile(vals, 50.0),
            "p95_ms": _percentile(vals, 95.0),
            "p99_ms": _percentile(vals, 99.0),
            "mean_ms": round(sum(vals) / len(vals), 4),
        }

    self_rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_rss_kb = max([self_rss_kb, *worker_rss_kbs])
    peak_rss_mb = round(peak_rss_kb / 1024.0, 2)
    aggregate_worker_rss_mb = round(sum(worker_rss_kbs) / 1024.0, 2)

    calls_per_sec = round(total_reports / elapsed_s, 2)
    effective_cps = max(calls_per_sec, 1e-6)

    avg_cps_100k = 100_000.0 / 86_400.0
    avg_cps_1m = 1_000_000.0 / 86_400.0
    peak_10x_cps_100k = 10.0 * avg_cps_100k
    peak_10x_cps_1m = 10.0 * avg_cps_1m

    summary: dict[str, Any] = {
        "schema_version": "1.0",
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "calls_requested": calls,
        "procs": len(shard_args),
        "workers_per_proc": workers,
        "pool_size": effective_pool,
        "setup_s": setup_s,
        "elapsed_s": round(elapsed_s, 3),
        "n_ingested": total_ingested,
        "n_reports": total_reports,
        "n_dlq": total_dlq,
        "calls_per_sec": calls_per_sec,
        "peak_rss_mb": peak_rss_mb,
        "aggregate_worker_rss_mb": aggregate_worker_rss_mb,
        "stage_latencies_ms": stage_latencies_ms,
        "extrapolation": {
            "seconds_for_100k_calls": round(100_000.0 / effective_cps, 2),
            "seconds_for_1m_calls": round(1_000_000.0 / effective_cps, 2),
            "daily_capacity_calls": int(effective_cps * 86_400.0),
            "peak_5_cps_headroom_x": round(effective_cps / 5.0, 2),
            "avg_cps_100k_day": round(avg_cps_100k, 3),
            "peak_10x_cps_100k_day": round(peak_10x_cps_100k, 3),
            "meets_100k_day_10x_burst": effective_cps >= peak_10x_cps_100k,
            "avg_cps_1m_day": round(avg_cps_1m, 3),
            "peak_10x_cps_1m_day": round(peak_10x_cps_1m, 3),
            "meets_1m_day_10x_burst": effective_cps >= peak_10x_cps_1m,
        },
    }

    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary
