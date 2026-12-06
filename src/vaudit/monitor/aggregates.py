"""Daily violation aggregates computation and SQLite materialization (WS6.2, spec §11.3)."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

GroupDimension = Literal["bot_version", "va_id"]

_CREATE_AGG_DAILY_SQL = """
CREATE TABLE IF NOT EXISTS agg_daily (
    date TEXT NOT NULL,
    va_id TEXT NOT NULL,
    bot_version TEXT NOT NULL,
    policy_id TEXT NOT NULL,
    n_calls INTEGER NOT NULL,
    n_violations INTEGER NOT NULL,
    PRIMARY KEY (date, va_id, bot_version, policy_id)
);
"""

_QUERY_AGG_SQL = """
SELECT
    CASE
        WHEN r.call_date != '' THEN r.call_date
        ELSE substr(json_extract(r.report, '$.meta.started_at'), 1, 10)
    END AS call_date,
    r.va_id,
    r.bot_version,
    res.policy_id,
    COUNT(*) AS n_calls,
    SUM(CASE WHEN res.status = 'violation' THEN 1 ELSE 0 END) AS n_violations
FROM reports r
JOIN results res
  ON r.call_id = res.call_id
 AND r.catalogue_version = res.catalogue_version
WHERE res.status NOT IN ('not_applicable', 'not_implemented')
GROUP BY call_date, r.va_id, r.bot_version, res.policy_id
ORDER BY call_date ASC, r.va_id ASC, r.bot_version ASC, res.policy_id ASC
"""


@dataclass(frozen=True, slots=True)
class DailyAggregate:
    """Daily policy evaluation and violation counts per (date, va_id, bot_version, policy_id)."""

    date: str
    va_id: str
    bot_version: str
    policy_id: str
    n_calls: int
    n_violations: int

    @property
    def rate(self) -> float:
        """Observed violation rate for this cell."""
        return self.n_violations / self.n_calls if self.n_calls > 0 else 0.0


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise FileNotFoundError(f"Audit database not found: {db_path}")
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def compute_daily_aggregates(db_path: Path | str) -> list[DailyAggregate]:
    """Compute daily per-(date, va_id, bot_version, policy_id) counts from vaudit.db."""
    path = Path(db_path)
    conn = _open_readonly(path)
    try:
        rows = conn.execute(_QUERY_AGG_SQL).fetchall()
    finally:
        conn.close()

    return [
        DailyAggregate(
            date=str(row["call_date"]),
            va_id=str(row["va_id"]),
            bot_version=str(row["bot_version"]),
            policy_id=str(row["policy_id"]),
            n_calls=int(row["n_calls"]),
            n_violations=int(row["n_violations"] or 0),
        )
        for row in rows
        if row["call_date"]
    ]


def materialize_daily_aggregates(
    db_path: Path | str,
    aggregates: Sequence[DailyAggregate] | None = None,
) -> list[DailyAggregate]:
    """Compute (if omitted) and persist daily aggregates into the agg_daily SQLite table."""
    path = Path(db_path)
    rows = list(aggregates) if aggregates is not None else compute_daily_aggregates(path)

    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(_CREATE_AGG_DAILY_SQL)
        conn.execute("DELETE FROM agg_daily")
        conn.executemany(
            """
            INSERT INTO agg_daily (date, va_id, bot_version, policy_id, n_calls, n_violations)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (a.date, a.va_id, a.bot_version, a.policy_id, a.n_calls, a.n_violations)
                for a in rows
            ],
        )
        conn.commit()
    finally:
        conn.close()

    return rows


def rollup_aggregates(
    aggregates: Sequence[DailyAggregate],
    dimension: GroupDimension,
) -> dict[tuple[str, str, str], tuple[int, int]]:
    """Roll up daily aggregates to (date, group_value, policy_id) -> (n_calls, n_violations)."""
    grouped: dict[tuple[str, str, str], list[int]] = defaultdict(lambda: [0, 0])
    for agg in aggregates:
        group_val = agg.bot_version if dimension == "bot_version" else agg.va_id
        bucket = grouped[(agg.date, group_val, agg.policy_id)]
        bucket[0] += agg.n_calls
        bucket[1] += agg.n_violations
    return {key: (vals[0], vals[1]) for key, vals in grouped.items()}


def rollup_fleet_daily(
    aggregates: Sequence[DailyAggregate],
) -> dict[tuple[str, str], tuple[int, int]]:
    """Roll up daily aggregates across the entire fleet to (date, policy_id) -> (calls, viols)."""
    grouped: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    for agg in aggregates:
        bucket = grouped[(agg.date, agg.policy_id)]
        bucket[0] += agg.n_calls
        bucket[1] += agg.n_violations
    return {key: (vals[0], vals[1]) for key, vals in grouped.items()}


__all__ = [
    "DailyAggregate",
    "GroupDimension",
    "compute_daily_aggregates",
    "materialize_daily_aggregates",
    "rollup_aggregates",
    "rollup_fleet_daily",
]
