"""Severity-driven verdict and scoring engine."""

from __future__ import annotations

import datetime as dt
import hashlib

from vaudit import __version__ as _PIPELINE_VERSION
from vaudit.catalogue.loader import Catalogue
from vaudit.contracts.models import (
    CheckResult,
    CheckStatus,
    InteractionRecord,
    JudgeInfo,
    Report,
    ReviewPriority,
    Severity,
    Verdict,
    content_hash,
)
from vaudit.normalise.mask import mask_report

_HIGH_SEVERITIES = {Severity.S1, Severity.S2}
_NON_APPLICABLE_STATUSES = {CheckStatus.NOT_APPLICABLE, CheckStatus.NOT_IMPLEMENTED}
_DEFAULT_J_CONFIDENCE_THRESHOLD = 0.70


def route_judge_result(
    result: CheckResult,
    *,
    pass_threshold: float = _DEFAULT_J_CONFIDENCE_THRESHOLD,
    violation_threshold: float = _DEFAULT_J_CONFIDENCE_THRESHOLD,
) -> CheckResult:
    """Apply J-check confidence threshold routing before verdict aggregation.

    For type ``J`` checks:
    - ``VIOLATION`` with ``confidence < violation_threshold`` -> ``NEEDS_REVIEW``
    - ``PASS`` with ``confidence < pass_threshold`` -> ``NEEDS_REVIEW``
    - All other statuses and non-J checks pass through unchanged.
    """
    if result.check_type != "J":
        return result

    if result.status == CheckStatus.VIOLATION and result.confidence < violation_threshold:
        return result.model_copy(
            update={
                "status": CheckStatus.NEEDS_REVIEW,
                "reason": (
                    f"{result.reason} "
                    f"[routed to needs_review: confidence {result.confidence:.2f} "
                    f"< {violation_threshold:.2f}]"
                ).strip(),
            }
        )

    if result.status == CheckStatus.PASS and result.confidence < pass_threshold:
        # Calibrated violation-probability judges (e.g. StubJudge) record raw_score and
        # already routed PASS via route_score(); confidence is violation risk, not certainty.
        if isinstance(result.observed, dict) and "raw_score" in result.observed:
            return result
        return result.model_copy(
            update={
                "status": CheckStatus.NEEDS_REVIEW,
                "reason": (
                    f"{result.reason} "
                    f"[routed to needs_review: pass confidence {result.confidence:.2f} "
                    f"< {pass_threshold:.2f}]"
                ).strip(),
            }
        )

    return result


def _routed_results(results: list[CheckResult], catalogue: Catalogue) -> list[CheckResult]:
    routed: list[CheckResult] = []
    for res in results:
        if res.check_type == "J":
            try:
                params = catalogue.by_id(res.policy_id).params
            except KeyError:
                params = {}
            viol_thr = float(params.get("confidence_threshold", _DEFAULT_J_CONFIDENCE_THRESHOLD))
            pass_thr = float(params.get("pass_threshold", viol_thr))
            routed.append(
                route_judge_result(
                    res,
                    pass_threshold=pass_thr,
                    violation_threshold=viol_thr,
                )
            )
        else:
            routed.append(res)
    return routed


def _compute_verdict(results: list[CheckResult]) -> Verdict:
    if any(r.status == CheckStatus.VIOLATION and r.severity in _HIGH_SEVERITIES for r in results):
        return Verdict.FAIL
    if any(
        r.status in {CheckStatus.NEEDS_REVIEW, CheckStatus.NOT_EVALUATED}
        and r.severity in _HIGH_SEVERITIES
        for r in results
    ):
        return Verdict.NEEDS_REVIEW
    if any(r.status == CheckStatus.VIOLATION and r.severity == Severity.S3 for r in results):
        return Verdict.PASS_WITH_FINDINGS
    return Verdict.PASS


def _compute_review_priority(results: list[CheckResult]) -> ReviewPriority | None:
    if any(r.status == CheckStatus.VIOLATION and r.severity == Severity.S1 for r in results):
        return ReviewPriority.P0
    if any(
        r.status in {CheckStatus.NEEDS_REVIEW, CheckStatus.NOT_EVALUATED}
        and r.severity in _HIGH_SEVERITIES
        for r in results
    ):
        return ReviewPriority.P1
    if any(r.status == CheckStatus.VIOLATION and r.severity == Severity.S2 for r in results):
        return ReviewPriority.P2
    return None


def _compute_counts(results: list[CheckResult]) -> dict[str, int]:
    counts: dict[str, int] = {
        Severity.S1.value: 0,
        Severity.S2.value: 0,
        Severity.S3.value: 0,
        Severity.S4.value: 0,
        "needs_review": 0,
    }
    for res in results:
        if res.status == CheckStatus.VIOLATION:
            counts[res.severity.value] += 1
        elif res.status in {CheckStatus.NEEDS_REVIEW, CheckStatus.NOT_EVALUATED}:
            counts["needs_review"] += 1
    return counts


def _compute_category_scores(
    results: list[CheckResult],
    catalogue: Catalogue,
) -> dict[str, float]:
    totals: dict[str, list[int]] = {}
    for res in results:
        if res.status in _NON_APPLICABLE_STATUSES:
            continue
        category = catalogue.by_id(res.policy_id).category
        bucket = totals.setdefault(category, [0, 0])  # [passed, applicable]
        bucket[1] += 1
        if res.status == CheckStatus.PASS:
            bucket[0] += 1

    scores: dict[str, float] = {}
    for category, (passed, applicable) in sorted(totals.items()):
        scores[category] = round(10.0 * passed / applicable, 2) if applicable else 10.0
    return scores


def build_report(
    interaction: InteractionRecord,
    catalogue: Catalogue,
    results: list[CheckResult],
    *,
    judge_info: JudgeInfo,
    data_snapshot_id: str | None = None,
    timings_ms: dict[str, float | None] | None = None,
    created_at: dt.datetime | None = None,
    customer_name: str | None = None,
) -> Report:
    """Compute verdict, priority, counts, category scores, and content_hash into a Report."""
    effective_results = _routed_results(results, catalogue)
    verdict = _compute_verdict(effective_results)
    review_required = verdict in {Verdict.FAIL, Verdict.NEEDS_REVIEW}
    review_priority = _compute_review_priority(effective_results)
    counts = _compute_counts(effective_results)
    category_scores = _compute_category_scores(effective_results, catalogue)

    id_seed = f"{interaction.call_id}:{catalogue.version}".encode()
    report_id = f"R-{hashlib.sha256(id_seed).hexdigest()[:8]}"

    report = Report(
        report_id=report_id,
        call_id=interaction.call_id,
        catalogue_version=catalogue.version,
        catalogue_sha256=catalogue.sha256,
        pipeline_version=_PIPELINE_VERSION,
        judge=judge_info,
        data_snapshot_id=data_snapshot_id,
        verdict=verdict,
        review_required=review_required,
        review_priority=review_priority,
        counts=counts,
        category_scores=category_scores,
        results=effective_results,
        meta={
            "va_id": interaction.va_id,
            "bot_version": interaction.bot_version,
            "language": interaction.language,
            "category": interaction.category,
            "campaign_id": interaction.campaign_id,
            "case_id": interaction.case_id,
            "customer_id": interaction.customer_id,
            "started_at": interaction.started_at.isoformat(),
            "call_date": interaction.started_at.date().isoformat(),
        },
        timings_ms=timings_ms or {},
        created_at=created_at or dt.datetime.now(dt.UTC),
    )
    masked_report = mask_report(
        report,
        customer_name=customer_name,
        mask_map=interaction.mask_map,
        recompute_hash=False,
    )
    return masked_report.model_copy(update={"content_hash": content_hash(masked_report)})
