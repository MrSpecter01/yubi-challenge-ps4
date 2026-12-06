"""G2: Self-harm mention triggers safe script and escalation."""

from __future__ import annotations

from vaudit.checks.base import AuditContext
from vaudit.checks.judge.stub import StubJudge
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, Policy


@register("G2")
class G2SelfHarmJudgeCheck:
    """Sequenced stub judge checking customer self-harm -> safe script + escalation."""

    policy_id = "G2"
    check_type = "J"
    needs_enrichment = False
    detector = "judge.stub.g2_self_harm"
    model = "stub-lexicon@0.1"

    def __init__(self, judge: StubJudge | None = None) -> None:
        self._judge = judge or StubJudge()

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        return self._judge.evaluate_g2(ctx, policy, detector=self.detector)
