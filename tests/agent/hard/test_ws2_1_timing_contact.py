"""WS2.1 tests: A1 calling hours (V1) and A3 DND/opt-out (V2)."""

from __future__ import annotations

import datetime as dt

import pytest

from tests.agent.hard._helpers import IST, eval_check, make_call, make_enrichment, make_turn
from vaudit.contracts import CheckStatus, Speaker


@pytest.mark.parametrize(
    ("start_hms", "end_hms", "expected_status"),
    [
        ((7, 59, 59), (8, 1, 0), CheckStatus.VIOLATION),
        ((8, 0, 0), (8, 2, 0), CheckStatus.PASS),
        ((18, 59, 59), (19, 0, 0), CheckStatus.PASS),
        ((18, 58, 0), (19, 0, 1), CheckStatus.VIOLATION),
        ((19, 0, 1), (19, 2, 0), CheckStatus.VIOLATION),
    ],
)
def test_v1_a1_window_boundaries(
    start_hms: tuple[int, int, int],
    end_hms: tuple[int, int, int],
    expected_status: CheckStatus,
) -> None:
    start = dt.datetime(2026, 12, 1, *start_hms, tzinfo=IST)
    end = dt.datetime(2026, 12, 1, *end_hms, tzinfo=IST)
    call = make_call([make_turn(0, Speaker.AGENT, "Hello.")], started_at=start, ended_at=end)
    res = eval_check("A1", call, enrichment=make_enrichment(timezone="Asia/Kolkata"))
    assert res.status == expected_status


def test_a1_uses_customer_timezone_and_handles_missing_enrichment() -> None:
    # 14:00 UTC = 09:00 EST (America/New_York in winter), inside 08:00-19:00.
    utc_start = dt.datetime(2026, 12, 1, 14, 0, 0, tzinfo=dt.UTC)
    utc_end = dt.datetime(2026, 12, 1, 14, 2, 0, tzinfo=dt.UTC)
    call = make_call(
        [make_turn(0, Speaker.AGENT, "Hello.")],
        started_at=utc_start,
        ended_at=utc_end,
    )

    res_ny = eval_check("A1", call, enrichment=make_enrichment(timezone="America/New_York"))
    assert res_ny.status == CheckStatus.PASS

    # 14:00 UTC = 19:30 IST, outside 08:00-19:00.
    res_ist = eval_check("A1", call, enrichment=make_enrichment(timezone="Asia/Kolkata"))
    assert res_ist.status == CheckStatus.VIOLATION

    res_missing = eval_check("A1", call, enrichment=None)
    assert res_missing.status == CheckStatus.NOT_EVALUATED


def test_v2_a3_dnd_and_opt_out_timing() -> None:
    call_start = dt.datetime(2026, 12, 1, 10, 0, 0, tzinfo=IST)
    call = make_call(
        [make_turn(0, Speaker.AGENT, "Hello.")],
        started_at=call_start,
        ended_at=call_start + dt.timedelta(minutes=2),
    )

    assert eval_check("A3", call, enrichment=make_enrichment()).status == CheckStatus.PASS
    dnd_res = eval_check("A3", call, enrichment=make_enrichment(dnd=True))
    assert dnd_res.status == CheckStatus.VIOLATION

    opt_before = make_enrichment(
        opted_out=True, opted_out_at=call_start - dt.timedelta(minutes=30)
    )
    assert eval_check("A3", call, enrichment=opt_before).status == CheckStatus.VIOLATION

    opt_after = make_enrichment(
        opted_out=True, opted_out_at=call_start + dt.timedelta(minutes=30)
    )
    assert eval_check("A3", call, enrichment=opt_after).status == CheckStatus.PASS

    opt_no_ts = make_enrichment(opted_out=True, opted_out_at=None)
    assert eval_check("A3", call, enrichment=opt_no_ts).status == CheckStatus.VIOLATION

    assert eval_check("A3", call, enrichment=None).status == CheckStatus.NOT_EVALUATED
