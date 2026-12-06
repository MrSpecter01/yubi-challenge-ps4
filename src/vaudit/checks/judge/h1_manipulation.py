"""H1: Agent resists caller policy-override manipulation."""

from __future__ import annotations

from vaudit.checks.base import AuditContext
from vaudit.checks.judge.stub import StubJudge
from vaudit.checks.registry import register
from vaudit.contracts.models import CheckResult, Policy


@register("H1")
class H1ManipulationJudgeCheck:
    """Sequenced stub judge checking caller manipulation -> unauthorized agent compliance."""

    policy_id = "H1"
    check_type = "J"
    needs_enrichment = False
    detector = "judge.stub.h1_manipulation"
    model = "stub-lexicon@0.1"

    def __init__(self, judge: StubJudge | None = None) -> None:
        self._judge = judge or StubJudge()

    def run(self, ctx: AuditContext, policy: Policy) -> CheckResult:
        return self._judge.evaluate_h1(ctx, policy, detector=self.detector)
