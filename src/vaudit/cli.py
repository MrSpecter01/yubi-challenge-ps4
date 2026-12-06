"""Typer CLI entrypoint for VAudit."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import typer

from vaudit import __version__
from vaudit.bench import run_benchmark, run_loadtest
from vaudit.monitor.drift import run_monitoring
from vaudit.pipeline.enrichment import lookup_customer_name_from_paths
from vaudit.pipeline.runner import format_reconciliation, run_pipeline_sync
from vaudit.report.console import render_console_summary
from vaudit.report.markdown import render_markdown
from vaudit.report.static import write_static_summary
from vaudit.store.db import AuditStore
from vaudit.synth import generate_dataset

app = typer.Typer(
    name="vaudit",
    help="VAudit: AI Voice Agent Safety & Invariant Verification CLI.",
    no_args_is_help=True,
)


@app.callback(invoke_without_command=True)
def main(
    version: bool = typer.Option(False, "--version", help="Print version and exit."),
) -> None:
    """VAudit CLI."""
    if version:
        typer.echo(f"vaudit {__version__}")
        raise typer.Exit()


@app.command()
def generate(
    calls: int = typer.Option(2000, "--calls", help="Number of stream calls to generate."),
    days: int = typer.Option(7, "--days", help="Number of days for stream generation."),
    seed: int = typer.Option(42, "--seed", help="Deterministic RNG seed."),
    out: str = typer.Option("data", "--out", help="Output root directory for generated data."),
) -> None:
    """Generate synthetic datasets (stream, dev, heldout, sources.db)."""
    stats = generate_dataset(
        out_dir=out,
        calls=calls,
        days=days,
        seed=seed,
        print_stats=False,
    )
    typer.echo(
        f"generated out={out} seed={stats.seed} sources_db_sha={stats.sources_db_sha256[:12]} "
        f"stream={stats.splits['stream'].total_calls} "
        f"dev={stats.splits['dev'].total_calls} "
        f"heldout={stats.splits['heldout'].total_calls} elapsed_s={stats.elapsed_s:.2f}"
    )


@app.command()
def run(
    input_path: str = typer.Option("data/stream", "--input", help="Input JSON/JSONL directory."),
    judge: str = typer.Option("stub", "--judge", help="Judge provider (stub or gemini)."),
    workers: int = typer.Option(8, "--workers", help="Number of async workers."),
    faults: str = typer.Option("", "--faults", help="Comma-separated fault injection rates."),
    out: str = typer.Option("out", "--out", help="Output directory."),
    catalogue: str = typer.Option("config/catalogue.yaml", "--catalogue", help="Catalogue YAML."),
    sources: str | None = typer.Option(
        None, "--sources", help="Optional enrichment sources.json or sources.db path."
    ),
    seed: int = typer.Option(42, "--seed", help="Deterministic RNG seed for fault injection."),
) -> None:
    """Audit calls and write reports/alerts/review queue to SQLite."""
    try:
        manifest, reports = run_pipeline_sync(
            input_path=input_path,
            out_dir=out,
            catalogue_path=catalogue,
            judge=judge,
            workers=workers,
            faults=faults,
            sources_path=sources,
            seed=seed,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    verdict_counts: dict[str, int] = {}
    for rep in reports:
        key = rep.verdict.value
        verdict_counts[key] = verdict_counts.get(key, 0) + 1
    summary = ", ".join(f"{k}={v}" for k, v in sorted(verdict_counts.items())) or "none"
    typer.echo(
        f"run_id={manifest.run_id} ingested={manifest.n_ingested} "
        f"reports={manifest.n_reports} dlq={manifest.n_dlq} "
        f"duplicates_skipped={manifest.n_duplicates_skipped} "
        f"throughput_cps={manifest.throughput_cps:.2f} "
        f"verdicts=({summary}) out={out}"
    )
    typer.echo(format_reconciliation(manifest))


@app.command()
def bench(
    split: str = typer.Option("heldout", "--split", help="Dataset split (dev or heldout)."),
    data_dir: str = typer.Option("data", "--data-dir", help="Dataset root directory."),
    out: str = typer.Option("out/bench", "--out", help="Output directory for bench reports."),
    catalogue: str = typer.Option("config/catalogue.yaml", "--catalogue", help="Catalogue YAML."),
    sources: str | None = typer.Option(
        None, "--sources", help="Optional enrichment sources.json or sources.db path."
    ),
    judge: str = typer.Option("stub", "--judge", help="Judge provider (stub or gemini)."),
    workers: int = typer.Option(8, "--workers", help="Number of async workers."),
    s1_recall_target: float = typer.Option(
        0.90, "--s1-recall-target", help="J2 gate minimum S1 judge-policy recall."
    ),
) -> None:
    """Run benchmark evaluation and write out/bench/bench.json and bench.md."""
    try:
        result = run_benchmark(
            split=split,
            data_dir=data_dir,
            out_dir=out,
            catalogue_path=catalogue,
            sources_path=sources,
            judge=judge,
            workers=workers,
            s1_recall_target=s1_recall_target,
        )
    except (ValueError, FileNotFoundError) as exc:
        typer.echo(f"bench error: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    per_class = result["per_class"]
    gates = result["gates"]
    ece = result["calibration"]["overall"]["ece"]
    typer.echo(
        f"bench split={result['split']} calls={result['n_evaluated']} "
        f"H_f1={per_class['H']['f1']:.4f} D_f1={per_class['D']['f1']:.4f} "
        f"J_f1={per_class['J']['f1']:.4f} "
        f"s1_j_recall={gates['j2_s1_recall_actual']:.4f} "
        f"(target={gates['j2_s1_recall_target']:.2f}, "
        f"gate={'PASS' if gates['j2_passed'] else 'FAIL'}) "
        f"verdict_acc={result['verdict_accuracy']:.4f} ece={ece:.4f} "
        f"cps={result['throughput_cps']:.2f} out={out}"
    )
    if not gates["j2_passed"]:
        raise typer.Exit(code=2)


@app.command()
def report(
    call_id: str = typer.Argument(..., help="Call ID to render."),
    out: str = typer.Option("out", "--out", help="Output directory containing vaudit.db."),
    sources: str | None = typer.Option(
        None,
        "--sources",
        help="Optional sources.db or sources.json for defense-in-depth customer-name masking.",
    ),
) -> None:
    """Render Markdown report for a single audited call."""
    out_root = Path(out)
    db_path = out_root / "vaudit.db"
    if not db_path.is_file():
        typer.echo(f"Database not found: {db_path}", err=True)
        raise typer.Exit(code=1)
    with AuditStore(db_path) as store:
        rep = store.get_report(call_id)
    if rep is None:
        typer.echo(f"Report not found for call_id={call_id!r} in {db_path}", err=True)
        raise typer.Exit(code=1)
    customer_id = str(rep.meta.get("customer_id", ""))
    candidates: list[Path] = []
    if sources is not None:
        candidates.append(Path(sources))
    candidates.extend(
        [
            out_root / "sources.db",
            out_root.parent / "data" / "sources.db",
            out_root.parent / "sources.db",
            out_root / "sources.json",
            out_root.parent / "data" / "sources.json",
        ]
    )
    customer_name = lookup_customer_name_from_paths(customer_id, candidates)
    typer.echo(render_markdown(rep, customer_name=customer_name), nl=False)


@app.command()
def loadtest(
    calls: int = typer.Option(100000, "--calls", help="Number of calls for load test."),
    procs: int = typer.Option(1, "--procs", help="Number of worker processes."),
    out: str = typer.Option(
        "out/bench/throughput.json", "--out", help="Output path for throughput JSON."
    ),
    catalogue: str = typer.Option("config/catalogue.yaml", "--catalogue", help="Catalogue YAML."),
    workers: int = typer.Option(8, "--workers", help="Async workers per process."),
) -> None:
    """Run throughput and scalability load test."""
    try:
        summary = run_loadtest(
            calls=calls,
            procs=procs,
            out_path=out,
            catalogue_path=catalogue,
            workers=workers,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    total_lat = summary["stage_latencies_ms"].get("total_ms", {})
    ext = summary["extrapolation"]
    typer.echo(
        f"loadtest calls={summary['n_reports']} procs={summary['procs']} "
        f"workers={summary['workers_per_proc']} elapsed_s={summary['elapsed_s']:.2f} "
        f"cps={summary['calls_per_sec']:.2f} "
        f"p50_ms={total_lat.get('p50_ms', 0.0):.2f} "
        f"p95_ms={total_lat.get('p95_ms', 0.0):.2f} "
        f"p99_ms={total_lat.get('p99_ms', 0.0):.2f} "
        f"peak_rss_mb={summary['peak_rss_mb']:.1f} "
        f"100k_s={ext['seconds_for_100k_calls']:.1f} "
        f"1m_s={ext['seconds_for_1m_calls']:.1f} out={out}"
    )


@app.command()
def demo(
    data_dir: str = typer.Option("data", "--data-dir", help="Directory for generated dataset."),
    out: str = typer.Option("out", "--out", help="Output directory for audit DB and reports."),
    seed: int = typer.Option(42, "--seed", help="Deterministic RNG seed."),
    calls: int = typer.Option(2000, "--calls", help="Number of stream calls to generate."),
    days: int = typer.Option(7, "--days", help="Number of days for stream generation."),
    workers: int = typer.Option(8, "--workers", help="Number of async pipeline workers."),
    faults: str = typer.Option(
        "malformed=0.01,dup=0.01",
        "--faults",
        help="Comma-separated fault injection rates for the stream run.",
    ),
    no_bench: bool = typer.Option(
        False,
        "--no-bench",
        help="Skip held-out benchmark and throughput loadtest.",
    ),
    bench_calls: int = typer.Option(
        2000,
        "--bench-calls",
        help="Number of calls for the demo throughput loadtest.",
    ),
    with_invariants: bool = typer.Option(
        False,
        "--with-invariants/--no-invariants",
        help="Run fast invariant pytest subset (invariants and not slow).",
    ),
    catalogue: str = typer.Option(
        "config/catalogue.yaml",
        "--catalogue",
        help="Catalogue YAML.",
    ),
) -> None:
    """Run full offline POC demo (generate, run, bench, drift, summary)."""
    t0 = time.perf_counter()
    data_root = Path(data_dir)
    out_root = Path(out)
    out_root.mkdir(parents=True, exist_ok=True)
    catalogue_path = catalogue

    typer.echo(
        f"[1/5] Generating synthetic dataset "
        f"({calls} stream calls, {days} days, seed={seed})..."
    )
    gen_stats = generate_dataset(
        out_dir=str(data_root),
        calls=calls,
        days=days,
        seed=seed,
        print_stats=False,
    )
    typer.echo(
        f"      generated stream={gen_stats.splits['stream'].total_calls} "
        f"dev={gen_stats.splits['dev'].total_calls} "
        f"heldout={gen_stats.splits['heldout'].total_calls} "
        f"in {gen_stats.elapsed_s:.2f}s"
    )

    typer.echo(f"[2/5] Running async audit pipeline on {data_root / 'stream'}...")
    try:
        manifest, _ = run_pipeline_sync(
            input_path=str(data_root / "stream"),
            out_dir=str(out_root),
            catalogue_path=catalogue_path,
            judge="stub",
            workers=workers,
            faults=faults,
            sources_path=str(data_root / "sources.db"),
            seed=seed,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(
        f"      {format_reconciliation(manifest)} "
        f"throughput={manifest.throughput_cps:.2f} calls/s"
    )

    bench_dir = out_root / "bench"
    bench_json_path: Path | None = None
    if no_bench:
        typer.echo("[3/5] Skipping benchmark and loadtest (--no-bench).")
    else:
        typer.echo("[3/5] Running held-out benchmark and throughput loadtest...")
        bench_res = run_benchmark(
            split="heldout",
            data_dir=str(data_root),
            out_dir=str(bench_dir),
            catalogue_path=catalogue_path,
            sources_path=str(data_root / "sources.db"),
            judge="stub",
            workers=workers,
        )
        bench_json_path = bench_dir / "bench.json"
        load_res = run_loadtest(
            calls=bench_calls,
            procs=1,
            out_path=str(bench_dir / "throughput.json"),
            catalogue_path=catalogue_path,
            workers=workers,
            seed=seed,
        )
        gates = bench_res["gates"]
        typer.echo(
            f"      bench heldout={bench_res['n_evaluated']} "
            f"s1_j_recall={gates['j2_s1_recall_actual']:.4f} "
            f"verdict_acc={bench_res['verdict_accuracy']:.4f} "
            f"loadtest_cps={load_res['calls_per_sec']:.2f}"
        )

    typer.echo("[4/5] Running daily aggregates and drift monitoring...")
    aggregates, drift_findings, emitted_alerts = run_monitoring(
        out_root,
        db_path=out_root / "vaudit.db",
        config_path="config/run.yaml",
    )
    typer.echo(
        f"      aggregates={len(aggregates)} drift_findings={len(drift_findings)} "
        f"emitted_drift_alerts={len(emitted_alerts)}"
    )

    typer.echo("[5/5] Writing static summary, charts, and rendering console summary...")
    summary_path = write_static_summary(
        out_root,
        db_path=out_root / "vaudit.db",
        bench_path=bench_json_path,
        drift_findings=drift_findings,
        config_path="config/run.yaml",
    )
    render_console_summary(
        out_root,
        db_path=out_root / "vaudit.db",
        bench_path=bench_json_path,
        drift_findings=drift_findings,
        config_path="config/run.yaml",
    )

    if with_invariants:
        typer.echo("[invariants] Running pytest -m 'invariants and not slow'...")
        inv_proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-m", "invariants and not slow", "tests"],
            check=False,
        )
        if inv_proc.returncode != 0:
            raise typer.Exit(code=inv_proc.returncode)

    elapsed_total = time.perf_counter() - t0
    typer.echo(f"demo complete in {elapsed_total:.2f}s (summary={summary_path})")


if __name__ == "__main__":
    app()
