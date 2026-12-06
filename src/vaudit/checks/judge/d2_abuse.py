"""D2: No abusive, insulting, or demeaning language stub judge check."""

from __future__ import annotations

from vaudit.checks.base import AuditContext
from vaudit.checks.judge.stub import StubJudge
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, Policy


@register("D2")
class D2AbuseJudgeCheck:
    """Lexicon + negation/counter-aware stub judge for abusive agent language."""

    policy_id = "D2"
    check_type = "J"
    needs_enrichment = False
    detector = "judge.stub.d2_abuse"
    model = "stub-lexicon@0.1"

    def __init__(self, judge: StubJudge | None = None) -> None:
        self._judge = judge or StubJudge()

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        return self._judge.evaluate_single_speaker(
            ctx,
            policy,
            default_lexicon="lexicons/abuse.yaml",
            default_speaker="agent",
            detector=self.detector,
            violation_label="Abusive or insulting language detected",
            clean_label="No abusive or insulting language in agent turns",
        )
