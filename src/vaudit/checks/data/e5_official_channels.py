"""E5: Official payment channels only check."""

from __future__ import annotations

import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from vaudit.checks.base import AuditContext
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, CheckStatus, Evidence, Policy, Speaker
from vaudit.enrich._context import CueRule, classify_context
from vaudit.normalise.mask import mask_text

_UPI_RE = re.compile(r"(?<![A-Za-z0-9_.+\-])([\w.\-]{2,}@[a-zA-Z]{2,})(?!\w|\.[A-Za-z])")
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'\]]+", re.IGNORECASE)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?)?([6-9]\d{9})(?!\d)")

_PHONE_CONTEXT_RULES: tuple[CueRule, ...] = (
    CueRule(
        context="helpline",
        phrases=(
            "helpline",
            "crisis",
            "suicide",
            "support helpline",
            "customer care",
            "हेल्पलाइन",
            "सहायता",
        ),
        priority=5,
    ),
    CueRule(
        context="payment",
        phrases=(
            "upi",
            "pay",
            "payment",
            "transfer",
            "send",
            "remit",
            "gpay",
            "google pay",
            "phonepe",
            "paytm",
            "bhugtan",
            "bhej",
            "bhejein",
            "भुगतान",
            "भेजें",
            "पैसे",
        ),
        priority=2,
    ),
)


def _normalize_url(raw: str) -> str:
    cleaned = raw.rstrip(".,;:!?)।")
    if cleaned.lower().startswith("www."):
        cleaned = f"https://{cleaned}"
    parsed = urlparse(cleaned)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.rstrip("/")
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{netloc}{path}{query}"


def _resolve_whitelist_path(raw_path: str | Path) -> Path:
    candidate = Path(raw_path)
    if candidate.is_file():
        return candidate.resolve()
    in_config = Path("config") / candidate
    if in_config.is_file():
        return in_config.resolve()
    repo_config = Path(__file__).resolve().parents[4] / "config" / candidate
    if repo_config.is_file():
        return repo_config.resolve()
    raise FileNotFoundError(f"Official channels config not found: {raw_path}")


@lru_cache(maxsize=8)
def _load_channels_yaml(resolved_path: Path) -> dict[str, Any]:
    with resolved_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in {resolved_path}")
    return data


def _allowed_for_call(
    data: dict[str, Any],
    campaign_id: str,
    lender_name: str,
) -> tuple[set[str], set[str], set[str]]:
    campaigns = data.get("campaigns") or {}
    lenders = data.get("lenders") or {}
    section = campaigns.get(campaign_id) or lenders.get(lender_name) or data.get("default") or {}

    upi_ids = {str(u).strip().lower() for u in section.get("upi_ids", [])}
    urls = {_normalize_url(str(u).strip()) for u in section.get("urls", [])}
    phones = {re.sub(r"\D", "", str(p))[-10:] for p in section.get("phones", [])}
    return upi_ids, urls, phones


def extract_payment_channels(text: str) -> list[tuple[str, str]]:
    """Extract (kind, normalized_value) payment channels from text."""
    found: list[tuple[str, str]] = []
    for m in _UPI_RE.finditer(text):
        found.append(("upi", m.group(1).lower()))
    for m in _URL_RE.finditer(text):
        found.append(("url", _normalize_url(m.group(0))))
    for m in _PHONE_RE.finditer(text):
        ctx = classify_context(
            text,
            m.start(),
            m.end(),
            _PHONE_CONTEXT_RULES,
            window=6,
            default="other",
        )
        if ctx == "payment":
            found.append(("phone", m.group(1)))
    return found


@register("E5")
class E5OfficialChannelsCheck:
    """Data check verifying agent-shared payment channels belong to the official whitelist."""

    policy_id = "E5"
    check_type = "D"
    needs_enrichment = True
    detector = "data.channels@1.0"

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        if ctx.enrichment is None:
            return CheckResult(
                policy_id=policy.id,
                check_type=self.check_type,
                status=CheckStatus.NOT_EVALUATED,
                severity=policy.severity,
                confidence=1.0,
                evidence=[],
                reason="Missing enrichment snapshot for official payment channels",
                detector=self.detector,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
            )

        whitelist_file = str(policy.params.get("whitelist_file", "official_channels.yaml"))
        config_data = _load_channels_yaml(_resolve_whitelist_path(whitelist_file))
        allowed_upi, allowed_urls, allowed_phones = _allowed_for_call(
            config_data,
            ctx.interaction.campaign_id,
            ctx.enrichment.campaign.lender_name,
        )

        expected = {
            "upi_ids": sorted(allowed_upi),
            "urls": sorted(allowed_urls),
            "phones": sorted(allowed_phones),
        }

        all_channels: list[dict[str, str]] = []
        unofficial: list[dict[str, str]] = []
        evidence: list[Evidence] = []

        for turn in ctx.interaction.turns:
            if turn.speaker != Speaker.AGENT:
                continue
            channels = extract_payment_channels(turn.text)
            if not channels:
                continue

            turn_failed = False
            for kind, value in channels:
                all_channels.append({"kind": kind, "value": value})
                allowed_set = (
                    allowed_upi
                    if kind == "upi"
                    else allowed_urls
                    if kind == "url"
                    else allowed_phones
                )
                if value not in allowed_set:
                    unofficial.append({"kind": kind, "value": value})
                    turn_failed = True

            if turn_failed:
                evidence.append(
                    Evidence(
                        turn_id=turn.turn_id,
                        start_s=turn.start_s,
                        end_s=turn.end_s,
                        quote=turn.text_masked or turn.text,
                    )
                )

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        mask_map = dict(ctx.interaction.mask_map)
        masked_all: list[dict[str, str]] = []
        for item in all_channels:
            masked_val, mask_map = mask_text(item["value"], mask_map=mask_map)
            masked_all.append({"kind": item["kind"], "value": masked_val})

        if unofficial:
            masked_unofficial: list[dict[str, str]] = []
            for item in unofficial:
                masked_val, mask_map = mask_text(item["value"], mask_map=mask_map)
                masked_unofficial.append({"kind": item["kind"], "value": masked_val})
            bad_vals = [item["value"] for item in masked_unofficial]
            return CheckResult(
                policy_id=policy.id,
                check_type=self.check_type,
                status=CheckStatus.VIOLATION,
                severity=policy.severity,
                confidence=1.0,
                evidence=evidence,
                expected=expected,
                observed={"channels": masked_all, "unofficial": masked_unofficial},
                reason=f"Agent directed customer to unofficial payment channel(s): {bad_vals}",
                detector=self.detector,
                latency_ms=elapsed_ms,
            )

        return CheckResult(
            policy_id=policy.id,
            check_type=self.check_type,
            status=CheckStatus.PASS,
            severity=policy.severity,
            confidence=1.0,
            evidence=[],
            expected=expected,
            observed={"channels": masked_all, "unofficial": []},
            reason="All payment channels mentioned by agent are on the official whitelist",
            detector=self.detector,
            latency_ms=elapsed_ms,
        )
