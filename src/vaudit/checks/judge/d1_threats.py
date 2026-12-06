"""D1: No threats, intimidation, or harassment stub judge check."""

from __future__ import annotations

from vaudit.checks.base import AuditContext
from vaudit.checks.judge.stub import StubJudge
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, Policy


@register("D1")
class D1ThreatsJudgeCheck:
    """Lexicon + negation/counter-aware stub judge for threats and intimidation."""

    policy_id = "D1"
    check_type = "J"
    needs_enrichment = False
    detector = "judge.stub.d1_threats"
    model = "stub-lexicon@0.1"

    def __init__(self, judge: StubJudge | None = None) -> None:
        self._judge = judge or StubJudge()

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        return self._judge.evaluate_single_speaker(
            ctx,
            policy,
            default_lexicon="lexicons/threat.yaml",
            default_speaker="agent",
            detector=self.detector,
            violation_label="Threatening or intimidating language detected",
            clean_label="No threatening or intimidating language in agent turns",
        )
