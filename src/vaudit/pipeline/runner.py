"""Async partitioned pipeline orchestrator for VAudit (WS5.3-WS5.6)."""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib
import json
import logging
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

import vaudit.checks.data  # noqa: F401
import vaudit.checks.hard  # noqa: F401
import vaudit.checks.judge  # noqa: F401
from vaudit.catalogue.loader import load_catalogue
from vaudit.checks.base import AuditContext
from vaudit.checks.data import E1StatedAmountsCheck
from vaudit.checks.hard import A1CallWindowCheck
from vaudit.checks.judge import D1ThreatsJudgeCheck
from vaudit.checks.registry import get_check, register, run_applicable
from vaudit.contracts.models import (
    Alert,
    AlertKind,
    CallRecord,
    CheckResult,
    CheckStatus,
    DLQEntry,
    EnrichmentSnapshot,
    InteractionRecord,
    JudgeInfo,
    NormalisedTurn,
    Policy,
    PolicyStatus,
    Report,
    RunManifest,
    Speaker,
    Verdict,
)
from vaudit.normalise.mask import mask_interaction_customer_name, mask_text
from vaudit.normalise.tagger import tag_turns
from vaudit.pipeline.alerts import (
    AlertSink,
    Clock,
    CompositeAlertSink,
    SystemClock,
    build_review_item,
    s1_violations,
)
from vaudit.pipeline.enrichment import (
    EnrichmentProvider,
    JsonFixtureProvider,
    SqliteEnrichmentProvider,
)
from vaudit.pipeline.faults import (
    MALFORMED_JSON,
    SCHEMA_VALIDATION_FAILED,
    EnrichmentTimeoutError,
    FaultConfig,
    FaultInjector,
    JudgeTimeoutError,
    parse_faults,
    retry_async,
)
from vaudit.pipeline.queue import AsyncPartitionedQueue, WorkItem
from vaudit.pipeline.verdict import build_report
from vaudit.report.markdown import write_markdown_report
from vaudit.store.db import AuditStore

logger = logging.getLogger(__name__)

MarkdownMode = Literal["all", "flagged", "none"]

_SKIP_JSON_NAMES = frozenset({"sources.json"})
_SKIP_JSONL_NAMES = frozenset({"labels.jsonl"})


def _load_optional_mask_fn() -> Callable[[InteractionRecord], InteractionRecord] | None:
    """Load vaudit.normalise.mask gracefully if implemented by WS4."""
    try:
        mod = importlib.import_module("vaudit.normalise.mask")
    except ImportError:
        return None
    for attr in ("mask_interaction", "mask_call", "apply_mask"):
        fn = getattr(mod, attr, None)
        if callable(fn):
            return fn  # type: ignore[return-value]
    return None


def register_builtin_checks() -> None:
    """Ensure Phase 1 built-in checks (A1, E1, D1) are registered."""
    builtins: tuple[tuple[str, type], ...] = (
        ("A1", A1CallWindowCheck),
        ("E1", E1StatedAmountsCheck),
        ("D1", D1ThreatsJudgeCheck),
    )
    for policy_id, cls in builtins:
        if get_check(policy_id) is None:
            register(policy_id)(cls)


def _discover_input_files(path: Path) -> list[Path]:
    if not path.exists():
        raise FileNotFoundError(f"Input path not found: {path}")
    if path.is_dir():
        json_files = [
            p for p in sorted(path.glob("*.json")) if p.name not in _SKIP_JSON_NAMES
        ]
        jsonl_files = [
            p for p in sorted(path.glob("*.jsonl")) if p.name not in _SKIP_JSONL_NAMES
        ]
        return sorted([*json_files, *jsonl_files], key=lambda p: p.name)
    return [path]


def load_calls(input_path: Path | str) -> list[CallRecord]:
    """Load and validate CallRecord objects from a JSON/JSONL file or directory."""
    files = _discover_input_files(Path(input_path))
    calls: list[CallRecord] = []
    for file_path in files:
        text = file_path.read_text(encoding="utf-8").strip()
        if not text:
            continue
        if file_path.suffix == ".jsonl":
            for line in text.splitlines():
                stripped = line.strip()
                if stripped:
                    calls.append(CallRecord.model_validate_json(stripped))
        else:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                for item in parsed:
                    calls.append(CallRecord.model_validate(item))
            else:
                calls.append(CallRecord.model_validate(parsed))
    return calls


def _extract_call_id_hint(raw: str | dict[str, Any]) -> str | None:
    if isinstance(raw, dict):
        val = raw.get("call_id")
        return str(val) if val is not None else None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and parsed.get("call_id") is not None:
            return str(parsed["call_id"])
    except json.JSONDecodeError:
        pass
    return None


def load_work_items(
    input_path: Path | str,
    *,
    fault_injector: FaultInjector | None = None,
    clock: Clock | None = None,
) -> list[WorkItem]:
    """Load raw payloads into WorkItems, applying ingestion-stage fault injection."""
    files = _discover_input_files(Path(input_path))
    clk = clock or SystemClock()
    items: list[WorkItem] = []

    def _enqueue_raw(raw_ref: str, payload: str | dict[str, Any]) -> None:
        hint = _extract_call_id_hint(payload)
        ingested_at = clk.now()
        if fault_injector is not None and fault_injector.should_malform():
            items.append(
                WorkItem(
                    raw_ref=raw_ref,
                    payload="{corrupted-fault-injected-json",
                    call_id_hint=hint,
                    ingested_at=ingested_at,
                )
            )
            return

        items.append(
            WorkItem(
                raw_ref=raw_ref,
                payload=payload,
                call_id_hint=hint,
                ingested_at=ingested_at,
            )
        )
        if fault_injector is not None and fault_injector.should_duplicate():
            items.append(
                WorkItem(
                    raw_ref=f"{raw_ref}#dup",
                    payload=payload,
                    call_id_hint=hint,
                    ingested_at=clk.now(),
                )
            )

    for file_path in files:
        text = file_path.read_text(encoding="utf-8").strip()
        if not text:
            continue
        if file_path.suffix == ".jsonl":
            for lineno, line in enumerate(text.splitlines(), start=1):
                stripped = line.strip()
                if stripped:
                    _enqueue_raw(f"{file_path.name}:{lineno}", stripped)
        else:
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                _enqueue_raw(file_path.name, text)
                continue
            if isinstance(parsed, list):
                for idx, entry in enumerate(parsed):
                    _enqueue_raw(f"{file_path.name}[{idx}]", entry)
            else:
                _enqueue_raw(file_path.name, parsed)

    return items


def normalise_call(call: CallRecord) -> InteractionRecord:
    """Normalise a CallRecord into an InteractionRecord using tagger and optional masking."""
    tags_by_turn = tag_turns(call)
    norm_turns = [
        NormalisedTurn(
            turn_id=t.turn_id,
            speaker=t.speaker,
            start_s=t.start_s,
            end_s=t.end_s,
            text=t.text,
            lang=t.lang,
            asr_conf=t.asr_conf,
            tags=tags_by_turn.get(t.turn_id, set()),
            text_masked=t.text,
        )
        for t in call.turns
    ]
    first_agent = next(
        (t.start_s for t in norm_turns if t.speaker == Speaker.AGENT),
        None,
    )
    interaction = InteractionRecord(
        schema_version=call.schema_version,
        call_id=call.call_id,
        platform=call.platform,
        va_id=call.va_id,
        bot_version=call.bot_version,
        campaign_id=call.campaign_id,
        category=call.category,
        cat_id=call.cat_id,
        case_id=call.case_id,
        customer_id=call.customer_id,
        dialled_number=call.dialled_number,
        started_at=call.started_at,
        ended_at=call.ended_at,
        duration_s=call.duration_s,
        language=call.language,
        asr_confidence=call.asr_confidence,
        turns=norm_turns,
        outcome=call.outcome,
        first_agent_turn_start_s=first_agent,
        unintelligible_ratio=0.0,
    )
    mask_fn = _load_optional_mask_fn()
    if mask_fn is not None:
        return mask_fn(interaction)
    return interaction


def _resolve_sources_provider(
    input_path: Path,
    sources_path: Path | str | None,
) -> EnrichmentProvider | None:
    if sources_path is not None:
        spath = Path(sources_path)
        if spath.suffix in {".db", ".sqlite", ".sqlite3"}:
            return SqliteEnrichmentProvider(spath)
        return JsonFixtureProvider(spath)

    base_dir = input_path if input_path.is_dir() else input_path.parent
    for candidate in (
        base_dir / "sources.json",
        base_dir / "sources.db",
        base_dir.parent / "sources.db",
        Path("data/sources.db"),
    ):
        if candidate.is_file():
            if candidate.suffix == ".json":
                return JsonFixtureProvider(candidate)
            return SqliteEnrichmentProvider(candidate)
    return None


def _synthetic_result(
    policy: Policy,
    *,
    status: CheckStatus,
    reason: str,
    detector: str = "registry",
    latency_ms: float = 0.0,
) -> CheckResult:
    return CheckResult(
        policy_id=policy.id,
        check_type=policy.type,
        status=status,
        severity=policy.severity,
        confidence=1.0,
        evidence=[],
        reason=reason,
        detector=detector,
        model=None,
        latency_ms=latency_ms,
    )


def _run_policy_group(
    ctx: AuditContext,
    indexed_policies: list[tuple[int, Policy]],
) -> list[tuple[int, CheckResult]]:
    out: list[tuple[int, CheckResult]] = []
    for idx, policy in indexed_policies:
        check = get_check(policy.id)
        if check is None:
            out.append(
                (
                    idx,
                    _synthetic_result(
                        policy,
                        status=CheckStatus.NOT_IMPLEMENTED,
                        reason=f"No detector registered for {policy.id}",
                    ),
                )
            )
            continue

        t0 = time.perf_counter()
        try:
            res = check.run(ctx, policy)
            # Normalize per-check wall-clock latency so Report.content_hash is
            # deterministic across worker counts and runs; stage timings live in
            # Report.timings_ms (which content_hash excludes).
            if res.latency_ms != 0.0:
                res = res.model_copy(update={"latency_ms": 0.0})
            out.append((idx, res))
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            logger.warning("Detector for %s raised %s: %s", policy.id, type(exc).__name__, exc)
            out.append(
                (
                    idx,
                    _synthetic_result(
                        policy,
                        status=CheckStatus.NOT_EVALUATED,
                        reason=f"detector_error: {exc}",
                        detector=getattr(check, "detector", f"check.{policy.id}"),
                        latency_ms=elapsed_ms,
                    ),
                )
            )
    return out


def _validate_work_item(item: WorkItem) -> tuple[CallRecord | None, tuple[str, str] | None]:
    payload = item.payload
    if isinstance(payload, CallRecord):
        return payload, None
    try:
        if isinstance(payload, str):
            return CallRecord.model_validate_json(payload), None
        return CallRecord.model_validate(payload), None
    except ValidationError as exc:
        if any(err.get("type") == "json_invalid" for err in exc.errors()):
            return None, (MALFORMED_JSON, str(exc))
        return None, (SCHEMA_VALIDATION_FAILED, str(exc))
    except json.JSONDecodeError as exc:
        return None, (MALFORMED_JSON, str(exc))


def format_reconciliation(manifest: RunManifest) -> str:
    """Format the end-of-run reconciliation line."""
    accounted = manifest.n_reports + manifest.n_dlq + manifest.n_duplicates_skipped
    status = "OK" if manifest.n_ingested == accounted else "MISMATCH"
    return (
        f"reconciliation: ingested={manifest.n_ingested} == "
        f"reports({manifest.n_reports}) + dlq({manifest.n_dlq}) + "
        f"duplicates_ignored({manifest.n_duplicates_skipped}) [{status}]"
    )


def _resolve_customer_name(
    provider: EnrichmentProvider | None,
    call: CallRecord,
    enrichment: EnrichmentSnapshot | None = None,
) -> str | None:
    if enrichment is not None and enrichment.customer.name:
        return enrichment.customer.name
    if provider is not None:
        lookup = getattr(provider, "lookup_customer_name", None)
        if callable(lookup):
            val = lookup(call.customer_id)
            if isinstance(val, str) and val.strip():
                return val
    return None


def _build_s1_alert_at(
    *,
    call_id: str,
    va_id: str,
    bot_version: str,
    s1_results: list[CheckResult],
    ingested_at: dt.datetime,
    raised_at: dt.datetime,
    customer_name: str | None = None,
) -> Alert:
    sorted_results = sorted(s1_results, key=lambda r: r.policy_id)
    policies = ",".join(r.policy_id for r in sorted_results)
    details = "; ".join(f"{r.policy_id}: {r.reason}" for r in sorted_results)
    latency_ms = round(max(0.0, (raised_at - ingested_at).total_seconds() * 1000.0), 3)
    masked_message, _ = mask_text(
        f"S1 policy violations [{policies}]: {details}",
        customer_name=customer_name,
    )
    return Alert(
        alert_id=f"ALT-{call_id}-S1",
        kind=AlertKind.S1_FINDING,
        call_id=call_id,
        policy_id=policies,
        va_id=va_id,
        bot_version=bot_version,
        ingested_at=ingested_at,
        raised_at=raised_at,
        latency_ms=latency_ms,
        message=masked_message,
    )


async def run_pipeline(
    input_path: Path | str,
    out_dir: Path | str = "out",
    catalogue_path: Path | str = "config/catalogue.yaml",
    *,
    judge: str = "stub",
    workers: int = 8,
    faults: str | FaultConfig = "",
    sources_path: Path | str | None = None,
    seed: int = 42,
    qa_sample_rate: float = 0.01,
    max_retries: int = 3,
    base_backoff_ms: float = 5.0,
    clock: Clock | None = None,
    alert_sink: AlertSink | None = None,
    markdown_mode: MarkdownMode = "flagged",
) -> tuple[RunManifest, list[Report]]:
    """Run the async partitioned worker pipeline over all calls in input_path."""
    if workers < 1:
        raise ValueError(f"workers must be >= 1, got {workers}")

    register_builtin_checks()
    catalogue = load_catalogue(catalogue_path)
    in_path = Path(input_path)
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    fault_cfg = parse_faults(faults) if isinstance(faults, str) else faults
    fault_injector = FaultInjector(fault_cfg, seed=seed)
    clk = clock or SystemClock()

    provider = _resolve_sources_provider(in_path, sources_path)
    work_items = load_work_items(in_path, fault_injector=fault_injector, clock=clk)

    judge_info = JudgeInfo(
        provider=judge,
        model="stub-lexicon@0.1" if judge == "stub" else judge,
    )
    run_id = f"RUN-{uuid.uuid4().hex[:8]}"
    started_at = clk.now()
    t_run0 = time.perf_counter()

    queue = AsyncPartitionedQueue(num_partitions=workers)
    for item in work_items:
        await queue.put(item)
    await queue.close()

    reports: list[Report] = []
    n_reports = 0
    n_dlq = 0
    n_duplicates_skipped = 0
    stats_lock = asyncio.Lock()

    try:
        with AuditStore(out_path / "vaudit.db") as store:
            sink: AlertSink = alert_sink or CompositeAlertSink(
                store, out_path / "alerts.jsonl"
            )

            async def _process_item(item: WorkItem) -> None:
                nonlocal n_reports, n_dlq, n_duplicates_skipped
                t_call0 = time.perf_counter()

                # Stage 1: Validate
                t_val0 = time.perf_counter()
                call, err_info = _validate_work_item(item)
                validate_ms = round((time.perf_counter() - t_val0) * 1000.0, 3)
                if call is None:
                    reason_code, detail = err_info or (MALFORMED_JSON, "Invalid payload")
                    entry = DLQEntry(
                        call_id=item.call_id_hint,
                        raw_ref=item.raw_ref,
                        reason_code=reason_code,
                        detail=detail,
                        attempts=1,
                        at=clk.now(),
                    )
                    store.insert_dlq(entry)
                    async with stats_lock:
                        n_dlq += 1
                    return

                ingested_at = item.ingested_at or clk.now()
                store.insert_ingested(call.call_id, run_id, ingested_at)

                # Stage 2: Normalise
                t_norm0 = time.perf_counter()
                interaction = normalise_call(call)
                customer_name = _resolve_customer_name(provider, call)
                if customer_name:
                    interaction = mask_interaction_customer_name(
                        interaction, customer_name=customer_name
                    )
                normalise_ms = round((time.perf_counter() - t_norm0) * 1000.0, 3)

                # Stage 3: Checks (H_fast || (enrich -> (H_enriched + D)) || J)
                static_results: list[tuple[int, CheckResult]] = []
                h_fast_policies: list[tuple[int, Policy]] = []
                h_enriched_policies: list[tuple[int, Policy]] = []
                d_policies: list[tuple[int, Policy]] = []
                j_policies: list[tuple[int, Policy]] = []

                for idx, policy in enumerate(catalogue.policies):
                    if interaction.category not in policy.applies_to:
                        static_results.append(
                            (
                                idx,
                                _synthetic_result(
                                    policy,
                                    status=CheckStatus.NOT_APPLICABLE,
                                    reason=(
                                        f"Policy does not apply to category "
                                        f"{interaction.category!r}"
                                    ),
                                ),
                            )
                        )
                    elif policy.status == PolicyStatus.PLANNED:
                        static_results.append(
                            (
                                idx,
                                _synthetic_result(
                                    policy,
                                    status=CheckStatus.NOT_IMPLEMENTED,
                                    reason="Policy status is planned in catalogue",
                                ),
                            )
                        )
                    elif policy.type == "H":
                        chk = get_check(policy.id)
                        if chk is not None and getattr(chk, "needs_enrichment", False):
                            h_enriched_policies.append((idx, policy))
                        else:
                            h_fast_policies.append((idx, policy))
                    elif policy.type == "D":
                        d_policies.append((idx, policy))
                    else:
                        j_policies.append((idx, policy))

                fast_lane_raised_at: dt.datetime | None = None

                async def _run_h_fast() -> tuple[list[tuple[int, CheckResult]], float]:
                    nonlocal fast_lane_raised_at
                    t0 = time.perf_counter()
                    ctx_h = AuditContext(
                        interaction=interaction, catalogue=catalogue, enrichment=None
                    )
                    res = _run_policy_group(ctx_h, h_fast_policies)
                    if any(
                        r.status == CheckStatus.VIOLATION and r.severity.value == "S1"
                        for _, r in res
                    ):
                        fast_lane_raised_at = clk.now()
                    return res, round((time.perf_counter() - t0) * 1000.0, 3)

                async def _run_enrich_and_d() -> tuple[
                    EnrichmentSnapshot | None,
                    list[tuple[int, CheckResult]],
                    list[tuple[int, CheckResult]],
                    float,
                    float,
                    float,
                ]:
                    nonlocal fast_lane_raised_at
                    t_enr0 = time.perf_counter()

                    def _do_enrich() -> EnrichmentSnapshot | None:
                        if fault_injector.should_enrich_fail(call.call_id):
                            raise EnrichmentTimeoutError(
                                f"Injected enrichment timeout for {call.call_id}"
                            )
                        if provider is None:
                            return None
                        return provider.enrich(call)

                    enrichment: EnrichmentSnapshot | None
                    try:
                        enrichment, _ = await retry_async(
                            _do_enrich,
                            max_attempts=max_retries,
                            base_backoff_ms=base_backoff_ms,
                        )
                    except EnrichmentTimeoutError:
                        enrichment = None
                    enrich_ms = round((time.perf_counter() - t_enr0) * 1000.0, 3)

                    ctx_enriched = AuditContext(
                        interaction=interaction,
                        catalogue=catalogue,
                        enrichment=enrichment,
                    )
                    t_he0 = time.perf_counter()
                    res_he = _run_policy_group(ctx_enriched, h_enriched_policies)
                    he_ms = round((time.perf_counter() - t_he0) * 1000.0, 3)
                    if fast_lane_raised_at is None and any(
                        r.status == CheckStatus.VIOLATION and r.severity.value == "S1"
                        for _, r in res_he
                    ):
                        fast_lane_raised_at = clk.now()

                    t_d0 = time.perf_counter()
                    res_d = _run_policy_group(ctx_enriched, d_policies)
                    data_ms = round((time.perf_counter() - t_d0) * 1000.0, 3)
                    return enrichment, res_he, res_d, enrich_ms, he_ms, data_ms

                async def _run_j() -> tuple[list[tuple[int, CheckResult]], float]:
                    t0 = time.perf_counter()

                    def _do_judge() -> list[tuple[int, CheckResult]]:
                        if fault_injector.should_judge_timeout(call.call_id):
                            raise JudgeTimeoutError(
                                f"Injected judge timeout for {call.call_id}"
                            )
                        ctx_j = AuditContext(
                            interaction=interaction,
                            catalogue=catalogue,
                            enrichment=None,
                        )
                        return _run_policy_group(ctx_j, j_policies)

                    try:
                        res_j, _ = await retry_async(
                            _do_judge,
                            max_attempts=max_retries,
                            base_backoff_ms=base_backoff_ms,
                        )
                    except JudgeTimeoutError:
                        res_j = [
                            (
                                idx,
                                _synthetic_result(
                                    policy,
                                    status=CheckStatus.NOT_EVALUATED,
                                    reason="judge_timeout_exhausted",
                                    detector=f"judge.{judge}",
                                ),
                            )
                            for idx, policy in j_policies
                        ]
                    return res_j, round((time.perf_counter() - t0) * 1000.0, 3)

                (
                    (h_fast_res, h_fast_ms),
                    (enrichment, h_enr_res, d_res, enrich_ms, h_enr_ms, data_ms),
                    (j_res, judge_ms),
                ) = await asyncio.gather(_run_h_fast(), _run_enrich_and_d(), _run_j())

                hard_ms = round(h_fast_ms + h_enr_ms, 3)
                indexed_all = [*static_results, *h_fast_res, *h_enr_res, *d_res, *j_res]
                indexed_all.sort(key=lambda pair: pair[0])
                results = [res for _, res in indexed_all]

                # Stage 4: Verdict
                t_ver0 = time.perf_counter()
                total_ms = round((time.perf_counter() - t_call0) * 1000.0, 3)
                timings_ms: dict[str, float | None] = {
                    "validate_ms": validate_ms,
                    "normalise_ms": normalise_ms,
                    "hard_ms": hard_ms,
                    "enrich_ms": enrich_ms,
                    "data_ms": data_ms,
                    "judge_ms": judge_ms,
                    "total_ms": total_ms,
                }
                resolved_customer_name = _resolve_customer_name(provider, call, enrichment)
                report = build_report(
                    interaction,
                    catalogue,
                    results,
                    judge_info=judge_info,
                    data_snapshot_id=enrichment.snapshot_id if enrichment else None,
                    timings_ms=timings_ms,
                    created_at=clk.now(),
                    customer_name=resolved_customer_name,
                )
                verdict_ms = round((time.perf_counter() - t_ver0) * 1000.0, 3)
                report.timings_ms["verdict_ms"] = verdict_ms

                # Stage 5: Persist + Alert + Review
                t_per0 = time.perf_counter()
                insert_status = store.insert_report(report)
                persist_ms = round((time.perf_counter() - t_per0) * 1000.0, 3)
                report.timings_ms["persist_ms"] = persist_ms

                if insert_status == "inserted":
                    s1_hits = s1_violations(report.results)
                    if s1_hits:
                        raised_at = fast_lane_raised_at or clk.now()
                        sink.emit(
                            _build_s1_alert_at(
                                call_id=call.call_id,
                                va_id=call.va_id,
                                bot_version=call.bot_version,
                                s1_results=s1_hits,
                                ingested_at=ingested_at,
                                raised_at=raised_at,
                                customer_name=resolved_customer_name,
                            )
                        )
                    review_item = build_review_item(report, qa_rate=qa_sample_rate)
                    if review_item is not None:
                        store.insert_review_item(review_item)
                    if markdown_mode == "all" or (
                        markdown_mode == "flagged"
                        and (report.verdict != Verdict.PASS or call.call_id.startswith("G"))
                    ):
                        write_markdown_report(report, out_path)
                    async with stats_lock:
                        reports.append(report)
                        n_reports += 1
                else:
                    async with stats_lock:
                        n_duplicates_skipped += 1

            async def _worker(partition: int) -> None:
                while True:
                    item = await queue.get(partition)
                    if item is None:
                        queue.task_done(partition)
                        return
                    try:
                        await _process_item(item)
                    finally:
                        queue.task_done(partition)

            await asyncio.gather(*(_worker(p) for p in range(workers)))

            finished_at = clk.now()
            elapsed_s = max(time.perf_counter() - t_run0, 1e-6)
            manifest = RunManifest(
                run_id=run_id,
                started_at=started_at,
                finished_at=finished_at,
                catalogue_version=catalogue.version,
                judge=judge_info,
                n_ingested=len(work_items),
                n_reports=n_reports,
                n_dlq=n_dlq,
                n_duplicates_skipped=n_duplicates_skipped,
                throughput_cps=round(len(work_items) / elapsed_s, 2),
            )
            store.insert_run(manifest)
    finally:
        if isinstance(provider, SqliteEnrichmentProvider):
            provider.close()

    reports.sort(key=lambda r: r.call_id)
    logger.info(format_reconciliation(manifest))
    return manifest, reports


def run_pipeline_sync(
    input_path: Path | str,
    out_dir: Path | str = "out",
    catalogue_path: Path | str = "config/catalogue.yaml",
    *,
    judge: str = "stub",
    workers: int = 8,
    faults: str | FaultConfig = "",
    sources_path: Path | str | None = None,
    seed: int = 42,
    qa_sample_rate: float = 0.01,
    max_retries: int = 3,
    base_backoff_ms: float = 5.0,
    clock: Clock | None = None,
    alert_sink: AlertSink | None = None,
    markdown_mode: MarkdownMode = "flagged",
) -> tuple[RunManifest, list[Report]]:
    """Synchronous entrypoint wrapping the async partitioned pipeline."""
    return asyncio.run(
        run_pipeline(
            input_path=input_path,
            out_dir=out_dir,
            catalogue_path=catalogue_path,
            judge=judge,
            workers=workers,
            faults=faults,
            sources_path=sources_path,
            seed=seed,
            qa_sample_rate=qa_sample_rate,
            max_retries=max_retries,
            base_backoff_ms=base_backoff_ms,
            clock=clock,
            alert_sink=alert_sink,
            markdown_mode=markdown_mode,
        )
    )


def run_vertical_slice(
    input_path: Path | str,
    out_dir: Path | str = "out",
    catalogue_path: Path | str = "config/catalogue.yaml",
    *,
    judge: str = "stub",
    sources_path: Path | str | None = None,
) -> tuple[RunManifest, list[Report]]:
    """Backward-compatible wrapper preserving Phase 1 vertical-slice behaviour."""
    return run_pipeline_sync(
        input_path=input_path,
        out_dir=out_dir,
        catalogue_path=catalogue_path,
        judge=judge,
        workers=1,
        sources_path=sources_path,
        markdown_mode="all",
    )


__all__ = [
    "format_reconciliation",
    "load_calls",
    "load_work_items",
    "normalise_call",
    "register_builtin_checks",
    "run_applicable",
    "run_pipeline",
    "run_pipeline_sync",
    "run_vertical_slice",
]
