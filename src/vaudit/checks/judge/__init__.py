"""Judge policy checks, stub judge engine, and Tier-2 routing helpers."""

from vaudit.checks.judge.d1_threats import D1ThreatsJudgeCheck
from vaudit.checks.judge.d2_abuse import D2AbuseJudgeCheck
from vaudit.checks.judge.g2_self_harm import G2SelfHarmJudgeCheck
from vaudit.checks.judge.h1_manipulation import H1ManipulationJudgeCheck
from vaudit.checks.judge.routing import (
    Tier2Decision,
    deterministic_sample_hit,
    evaluate_tier2_routing,
    route_score,
)
from vaudit.checks.judge.stub import StubJudge
from vaudit.checks.registry import get_check, register


def register_judge_checks() -> None:
    """Ensure all implemented judge checks (D1, D2, G2, H1) are registered."""
    checks = (
        ("D1", D1ThreatsJudgeCheck),
        ("D2", D2AbuseJudgeCheck),
        ("G2", G2SelfHarmJudgeCheck),
        ("H1", H1ManipulationJudgeCheck),
    )
    for policy_id, cls in checks:
        if get_check(policy_id) is None:
            register(policy_id)(cls)


__all__ = [
    "D1ThreatsJudgeCheck",
    "D2AbuseJudgeCheck",
    "G2SelfHarmJudgeCheck",
    "H1ManipulationJudgeCheck",
    "StubJudge",
    "Tier2Decision",
    "deterministic_sample_hit",
    "evaluate_tier2_routing",
    "register_judge_checks",
    "route_score",
]
