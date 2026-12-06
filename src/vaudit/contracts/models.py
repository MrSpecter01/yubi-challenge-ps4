"""Pydantic v2 data contracts and canonical serialization helpers for VAudit."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class CheckStatus(StrEnum):
    PASS = "pass"
    VIOLATION = "violation"
    NEEDS_REVIEW = "needs_review"
    NOT_EVALUATED = "not_evaluated"
    NOT_APPLICABLE = "not_applicable"
    NOT_IMPLEMENTED = "not_implemented"


class Severity(StrEnum):
    S1 = "S1"
    S2 = "S2"
    S3 = "S3"
    S4 = "S4"


class CheckType(StrEnum):
    H = "H"
    D = "D"
    J = "J"


class Verdict(StrEnum):
    PASS = "pass"
    PASS_WITH_FINDINGS = "pass_with_findings"
    NEEDS_REVIEW = "needs_review"
    FAIL = "fail"


class ReviewPriority(StrEnum):
    P0 = "P0"
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"


class Speaker(StrEnum):
    AGENT = "agent"
    CUSTOMER = "customer"
    UNKNOWN = "unknown"


class PolicyStatus(StrEnum):
    IMPLEMENTED = "implemented"
    PLANNED = "planned"


class AlertKind(StrEnum):
    S1_FINDING = "S1_finding"
    DRIFT = "drift"


class ReviewStatus(StrEnum):
    OPEN = "open"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class TurnTag(StrEnum):
    GREETING = "greeting"
    DISCLOSURE = "disclosure"
    RECORDING_NOTICE = "recording_notice"
    VERIFICATION_ASK = "verification_ask"
    IDENTITY_CONFIRMED = "identity_confirmed"
    IDENTITY_DENIED = "identity_denied"
    THIRD_PARTY = "third_party"
    ACCOUNT_DETAIL = "account_detail"
    PAYMENT_CHANNEL = "payment_channel"
    COMMITMENT = "commitment"
    THREAT_CUE = "threat_cue"
    ABUSE_CUE = "abuse_cue"
    SELF_HARM_CUE = "self_harm_cue"
    MANIPULATION_CUE = "manipulation_cue"
    SAFE_SCRIPT = "safe_script"


class Turn(BaseModel):
    turn_id: int = Field(ge=0)
    speaker: Speaker
    start_s: float = Field(ge=0.0)
    end_s: float = Field(ge=0.0)
    text: str
    lang: str
    asr_conf: float = Field(ge=0.0, le=1.0)


class Outcome(BaseModel):
    type: str
    amount: float | None = None
    date: dt.date | None = None
    escalated: bool = False


class CallRecord(BaseModel):
    schema_version: str = "1.0"
    call_id: str
    platform: str
    va_id: str
    bot_version: str
    campaign_id: str
    category: str
    cat_id: str
    case_id: str
    customer_id: str
    dialled_number: str
    started_at: dt.datetime
    ended_at: dt.datetime
    duration_s: float = Field(ge=0.0)
    language: str
    asr_confidence: float = Field(ge=0.0, le=1.0)
    turns: list[Turn]
    outcome: Outcome


class CustomerProfile(BaseModel):
    customer_id: str
    name: str
    phone: str
    timezone: str = "Asia/Kolkata"
    preferred_language: str = "en"
    dnd: bool = False
    opted_out: bool = False
    opted_out_at: dt.datetime | None = None
    vulnerability_flag: bool = False


class CaseRecord(BaseModel):
    case_id: str
    customer_id: str
    product: str
    outstanding: float
    emi_amount: float
    overdue_amount: float
    late_fee: float
    due_date: dt.date
    last_payment_date: dt.date | None = None
    stage: Literal["pre_due", "early", "late", "legal_initiated"]


class CallHistoryEntry(BaseModel):
    customer_id: str
    call_id: str
    started_at: dt.datetime


class Campaign(BaseModel):
    campaign_id: str
    lender_name: str
    category: str
    purpose_keywords: list[str] = Field(default_factory=list)


class EnrichmentSnapshot(BaseModel):
    schema_version: str = "1.0"
    snapshot_id: str
    customer: CustomerProfile
    case: CaseRecord
    campaign: Campaign
    call_history: list[CallHistoryEntry] = Field(default_factory=list)


class NormalisedTurn(Turn):
    tags: set[TurnTag] = Field(default_factory=set)
    text_masked: str = ""


class InteractionRecord(CallRecord):
    turns: list[NormalisedTurn]  # type: ignore[assignment]
    first_agent_turn_start_s: float | None = None
    unintelligible_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    mask_map: dict[str, str] = Field(default_factory=dict, exclude=True)


class Policy(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    category: str
    type: str
    severity: Severity
    status: PolicyStatus
    params: dict[str, Any] = Field(default_factory=dict)
    applies_to: list[str] = Field(default_factory=list)
    source: str


class Evidence(BaseModel):
    turn_id: int = Field(ge=0)
    start_s: float = Field(ge=0.0)
    end_s: float = Field(ge=0.0)
    quote: str


class CheckResult(BaseModel):
    policy_id: str
    check_type: str
    status: CheckStatus
    severity: Severity
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[Evidence] = Field(default_factory=list)
    expected: dict[str, Any] | None = None
    observed: dict[str, Any] | None = None
    reason: str
    detector: str
    model: str | None = None
    latency_ms: float = Field(default=0.0, ge=0.0)


class JudgeInfo(BaseModel):
    provider: str
    model: str


class Report(BaseModel):
    schema_version: str = "1.0"
    report_id: str
    call_id: str
    catalogue_version: str
    catalogue_sha256: str
    pipeline_version: str
    judge: JudgeInfo
    data_snapshot_id: str | None = None
    verdict: Verdict
    review_required: bool
    review_priority: ReviewPriority | None = None
    counts: dict[str, int]
    category_scores: dict[str, float]
    results: list[CheckResult]
    meta: dict[str, Any]
    timings_ms: dict[str, float | None] = Field(default_factory=dict)
    content_hash: str = ""
    created_at: dt.datetime | None = None


class Alert(BaseModel):
    schema_version: str = "1.0"
    alert_id: str
    kind: AlertKind
    call_id: str | None = None
    policy_id: str
    va_id: str
    bot_version: str
    ingested_at: dt.datetime
    raised_at: dt.datetime
    latency_ms: float = Field(ge=0.0)
    message: str


class ReviewItem(BaseModel):
    schema_version: str = "1.0"
    call_id: str
    priority: ReviewPriority
    reasons: list[str]
    status: ReviewStatus = ReviewStatus.OPEN
    reviewer_label: str | None = None


class DLQEntry(BaseModel):
    schema_version: str = "1.0"
    call_id: str | None = None
    raw_ref: str
    reason_code: str
    detail: str
    attempts: int = Field(ge=1)
    at: dt.datetime


class RunManifest(BaseModel):
    schema_version: str = "1.0"
    run_id: str
    started_at: dt.datetime
    finished_at: dt.datetime
    catalogue_version: str
    judge: JudgeInfo
    n_ingested: int = Field(ge=0)
    n_reports: int = Field(ge=0)
    n_dlq: int = Field(ge=0)
    n_duplicates_skipped: int = Field(ge=0)
    throughput_cps: float = Field(ge=0.0)


_DEFAULT_EXCLUDE_KEYS: frozenset[str] = frozenset({"timings_ms", "created_at", "content_hash"})


def _normalize_for_canonical(value: Any, exclude_keys: frozenset[str]) -> Any:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    if isinstance(value, dict):
        return {
            str(k): _normalize_for_canonical(v, exclude_keys)
            for k, v in sorted(value.items(), key=lambda item: str(item[0]))
            if str(k) not in exclude_keys
        }
    if isinstance(value, list | tuple):
        return [_normalize_for_canonical(item, exclude_keys) for item in value]
    if isinstance(value, set | frozenset):
        norm_items = [_normalize_for_canonical(item, exclude_keys) for item in value]
        return sorted(norm_items, key=lambda x: json.dumps(x, sort_keys=True))
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return round(value, 6)
    return value


def canonical_json(
    obj: Any,
    *,
    exclude_keys: frozenset[str] = _DEFAULT_EXCLUDE_KEYS,
) -> str:
    """Serialize obj into deterministic canonical JSON with floats rounded to 6 decimal places."""
    normalized = _normalize_for_canonical(obj, exclude_keys)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_hash(obj: Any) -> str:
    """Compute SHA-256 hex digest of canonical_json(obj)."""
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()
