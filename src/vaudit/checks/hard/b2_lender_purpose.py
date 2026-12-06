"""B2: Lender name and call purpose stated in opening agent turns."""

from __future__ import annotations

import re
import time

from vaudit.checks.base import AuditContext
from vaudit.checks.hard._common import make_result, turn_evidence
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, CheckStatus, Policy, Speaker
from vaudit.normalise.tagger import normalise_text

_PURPOSE_ALIASES: dict[str, tuple[str, ...]] = {
    "loan": ("लोन", "ऋण", "karz"),
    "emi": ("किस्त", "kist", "instalment", "installment"),
    "payment": ("भुगतान", "bhugtan"),
    "bhugtan": ("भुगतान", "payment"),
    "overdue": ("बकाया", "bakaya", "baaki"),
}


def _phrase_present(phrase: str, norm_texts: list[str]) -> bool:
    norm_phrase = normalise_text(phrase)
    if not norm_phrase:
        return False
    pattern = rf"(?:^|\s){re.escape(norm_phrase)}(?=$|\s)"
    return any(re.search(pattern, text) is not None for text in norm_texts)


def _expand_purpose_keywords(keywords: list[str]) -> list[str]:
    expanded: list[str] = []
    seen: set[str] = set()
    for raw in keywords:
        norm_kw = normalise_text(raw)
        if norm_kw and norm_kw not in seen:
            seen.add(norm_kw)
            expanded.append(norm_kw)
        for alias in _PURPOSE_ALIASES.get(norm_kw, ()):
            norm_alias = normalise_text(alias)
            if norm_alias and norm_alias not in seen:
                seen.add(norm_alias)
                expanded.append(norm_alias)
    return expanded


@register("B2")
class B2LenderPurposeCheck:
    """Hard check verifying lender name and purpose keyword in the first N agent turns."""

    policy_id = "B2"
    check_type = "H"
    needs_enrichment = True
    detector = "hard.b2_lender_purpose"

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        t0 = time.perf_counter()
        if ctx.enrichment is None:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.NOT_EVALUATED,
                reason="Missing enrichment snapshot for campaign lender and purpose keywords",
                started_perf=t0,
            )

        max_agent_turns = int(policy.params.get("max_agent_turns", 2))
        opening_turns = [
            t for t in ctx.interaction.turns if t.speaker == Speaker.AGENT
        ][:max_agent_turns]
        if not opening_turns:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.NOT_EVALUATED,
                reason="No agent turns present to evaluate lender and call purpose",
                started_perf=t0,
            )

        campaign = ctx.enrichment.campaign
        norm_texts = [normalise_text(t.text) for t in opening_turns]
        lender_found = _phrase_present(campaign.lender_name, norm_texts)
        keywords = _expand_purpose_keywords(list(campaign.purpose_keywords))
        matched_keywords = [kw for kw in keywords if _phrase_present(kw, norm_texts)]
        purpose_found = bool(matched_keywords) if keywords else True

        expected = {
            "lender_name": campaign.lender_name,
            "purpose_keywords": list(campaign.purpose_keywords),
            "max_agent_turns": max_agent_turns,
        }
        observed = {
            "lender_found": lender_found,
            "matched_purpose_keywords": matched_keywords,
            "checked_turn_ids": [t.turn_id for t in opening_turns],
        }

        if lender_found and purpose_found:
            return make_result(
                policy,
                check_type=self.check_type,
                detector=self.detector,
                status=CheckStatus.PASS,
                expected=expected,
                observed=observed,
                reason=f"Lender {campaign.lender_name!r} and call purpose stated in opening turns",
                started_perf=t0,
            )

        missing: list[str] = []
        if not lender_found:
            missing.append(f"lender_name ({campaign.lender_name!r})")
        if not purpose_found:
            missing.append("purpose keyword")

        return make_result(
            policy,
            check_type=self.check_type,
            detector=self.detector,
            status=CheckStatus.VIOLATION,
            evidence=[turn_evidence(opening_turns[0])],
            expected=expected,
            observed=observed,
            reason=f"Missing {', '.join(missing)} in first {max_agent_turns} agent turns",
            started_perf=t0,
        )
