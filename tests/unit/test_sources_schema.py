"""Unit tests for src/vaudit/store/sources_schema.sql."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def test_sources_schema_executes_cleanly() -> None:
    sql = Path("src/vaudit/store/sources_schema.sql").read_text(encoding="utf-8")
    conn = sqlite3.connect(":memory:")
    conn.executescript(sql)
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    conn.close()
    assert {"customers", "cases", "campaigns", "call_history"}.issubset(tables)
