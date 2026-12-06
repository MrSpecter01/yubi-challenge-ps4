"""SQLite WAL-mode persistence for VAudit."""

from __future__ import annotations

import datetime as dt
import json
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Literal

from vaudit.contracts.models import (
    Alert,
    AlertKind,
    DLQEntry,
    Report,
    ReviewItem,
    ReviewPriority,
    ReviewStatus,
    RunManifest,
)
from vaudit.normalise.mask import mask_report, mask_text

logger = logging.getLogger(__name__)

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")

InsertStatus = Literal["inserted", "duplicate_same", "duplicate_conflict"]


class AuditStore:
    """Pragmatic SQLite store with WAL mode and idempotent report writes."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self.init_schema()

    def init_schema(self) -> None:
        schema_sql = _SCHEMA_PATH.read_text(encoding="utf-8")
        with self._lock:
            self._conn.executescript(schema_sql)
            cols = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(dlq)").fetchall()
            }
            if "raw_ref" not in cols:
                self._conn.execute("ALTER TABLE dlq ADD COLUMN raw_ref TEXT NOT NULL DEFAULT ''")
            self._conn.commit()

    def insert_run(self, manifest: RunManifest) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO runs (run_id, manifest) VALUES (?, ?)",
                (manifest.run_id, manifest.model_dump_json()),
            )
            self._conn.commit()

    def insert_ingested(self, call_id: str, run_id: str, ingested_at: dt.datetime) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO ingested (call_id, run_id, ingested_at) VALUES (?, ?, ?)",
                (call_id, run_id, ingested_at.isoformat()),
            )
            self._conn.commit()

    def insert_report(self, report: Report) -> InsertStatus:
        """Persist report and its check results idempotently.

        Returns 'inserted', 'duplicate_same', or 'duplicate_conflict'.
        """
        report = mask_report(report)
        created_at = (report.created_at or dt.datetime.now(dt.UTC)).isoformat()
        va_id = str(report.meta.get("va_id", ""))
        bot_version = str(report.meta.get("bot_version", ""))
        language = str(report.meta.get("language", ""))
        call_date = str(report.meta.get("call_date", ""))
        priority = report.review_priority.value if report.review_priority else None

        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO reports (
                    call_id, catalogue_version, report_id, verdict, review_priority,
                    va_id, bot_version, language, call_date, content_hash, report, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(call_id, catalogue_version) DO NOTHING
                """,
                (
                    report.call_id,
                    report.catalogue_version,
                    report.report_id,
                    report.verdict.value,
                    priority,
                    va_id,
                    bot_version,
                    language,
                    call_date,
                    report.content_hash,
                    report.model_dump_json(),
                    created_at,
                ),
            )

            if cur.rowcount == 0:
                row = self._conn.execute(
                    "SELECT content_hash FROM reports WHERE call_id = ? AND catalogue_version = ?",
                    (report.call_id, report.catalogue_version),
                ).fetchone()
                self._conn.commit()
                if row is not None and row["content_hash"] != report.content_hash:
                    logger.error(
                        "Idempotency content_hash mismatch for (%s, %s): existing=%s new=%s",
                        report.call_id,
                        report.catalogue_version,
                        row["content_hash"],
                        report.content_hash,
                    )
                    return "duplicate_conflict"
                return "duplicate_same"

            self._conn.executemany(
                """
                INSERT INTO results (
                    call_id, catalogue_version, policy_id, check_type,
                    status, severity, confidence, detector
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(call_id, catalogue_version, policy_id) DO NOTHING
                """,
                [
                    (
                        report.call_id,
                        report.catalogue_version,
                        res.policy_id,
                        res.check_type,
                        res.status.value,
                        res.severity.value,
                        res.confidence,
                        res.detector,
                    )
                    for res in report.results
                ],
            )
            self._conn.commit()
            return "inserted"

    def insert_alert(self, alert: Alert) -> None:
        masked_message, _ = mask_text(alert.message)
        if masked_message != alert.message:
            alert = alert.model_copy(update={"message": masked_message})
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO alerts (
                    alert_id, kind, call_id, policy_id, va_id, bot_version,
                    ingested_at, raised_at, latency_ms, message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    alert.alert_id,
                    alert.kind.value,
                    alert.call_id,
                    alert.policy_id,
                    alert.va_id,
                    alert.bot_version,
                    alert.ingested_at.isoformat(),
                    alert.raised_at.isoformat(),
                    alert.latency_ms,
                    alert.message,
                ),
            )
            self._conn.commit()

    def insert_review_item(self, item: ReviewItem) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO review_queue (
                    call_id, priority, reasons, status, label
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    item.call_id,
                    item.priority.value,
                    json.dumps(item.reasons),
                    item.status.value,
                    json.dumps(item.reviewer_label) if item.reviewer_label is not None else None,
                ),
            )
            self._conn.commit()

    def insert_dlq(self, entry: DLQEntry) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO dlq (call_id, raw_ref, reason_code, detail, attempts, at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.call_id,
                    entry.raw_ref,
                    entry.reason_code,
                    entry.detail,
                    entry.attempts,
                    entry.at.isoformat(),
                ),
            )
            self._conn.commit()

    def get_report(self, call_id: str, catalogue_version: str | None = None) -> Report | None:
        with self._lock:
            if catalogue_version is not None:
                row = self._conn.execute(
                    "SELECT report FROM reports WHERE call_id = ? AND catalogue_version = ?",
                    (call_id, catalogue_version),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT report FROM reports WHERE call_id = ? ORDER BY created_at DESC LIMIT 1",
                    (call_id,),
                ).fetchone()
        if row is None:
            return None
        return Report.model_validate_json(row["report"])

    def get_run(self, run_id: str) -> RunManifest | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT manifest FROM runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return RunManifest.model_validate_json(row["manifest"])

    def list_reports(self, limit: int | None = None) -> list[Report]:
        query = "SELECT report FROM reports ORDER BY call_id ASC"
        params: tuple[int, ...] = ()
        if limit is not None:
            query += " LIMIT ?"
            params = (limit,)
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [Report.model_validate_json(r["report"]) for r in rows]

    def list_alerts(self, call_id: str | None = None) -> list[Alert]:
        with self._lock:
            if call_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM alerts WHERE call_id = ? ORDER BY raised_at ASC, alert_id ASC",
                    (call_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM alerts ORDER BY raised_at ASC, alert_id ASC"
                ).fetchall()
        return [
            Alert(
                alert_id=r["alert_id"],
                kind=AlertKind(r["kind"]),
                call_id=r["call_id"],
                policy_id=r["policy_id"],
                va_id=r["va_id"],
                bot_version=r["bot_version"],
                ingested_at=dt.datetime.fromisoformat(r["ingested_at"]),
                raised_at=dt.datetime.fromisoformat(r["raised_at"]),
                latency_ms=float(r["latency_ms"]),
                message=r["message"],
            )
            for r in rows
        ]

    def list_review_items(self, status: str | None = None) -> list[ReviewItem]:
        with self._lock:
            if status is not None:
                rows = self._conn.execute(
                    "SELECT * FROM review_queue WHERE status = ? "
                    "ORDER BY priority ASC, call_id ASC",
                    (status,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM review_queue ORDER BY priority ASC, call_id ASC"
                ).fetchall()
        items: list[ReviewItem] = []
        for r in rows:
            raw_label = r["label"]
            label = json.loads(raw_label) if raw_label is not None else None
            items.append(
                ReviewItem(
                    call_id=r["call_id"],
                    priority=ReviewPriority(r["priority"]),
                    reasons=json.loads(r["reasons"]),
                    status=ReviewStatus(r["status"]),
                    reviewer_label=label,
                )
            )
        return items

    def list_dlq(self) -> list[DLQEntry]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM dlq ORDER BY id ASC").fetchall()
        return [
            DLQEntry(
                call_id=r["call_id"],
                raw_ref=r["raw_ref"],
                reason_code=r["reason_code"],
                detail=r["detail"],
                attempts=int(r["attempts"]),
                at=dt.datetime.fromisoformat(r["at"]),
            )
            for r in rows
        ]

    def _count(self, table: str) -> int:
        with self._lock:
            row = self._conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()
        return int(row["cnt"]) if row is not None else 0

    def count_reports(self) -> int:
        return self._count("reports")

    def count_dlq(self) -> int:
        return self._count("dlq")

    def count_alerts(self) -> int:
        return self._count("alerts")

    def count_review_queue(self) -> int:
        return self._count("review_queue")

    def count_ingested(self, run_id: str | None = None) -> int:
        with self._lock:
            if run_id is not None:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM ingested WHERE run_id = ?",
                    (run_id,),
                ).fetchone()
            else:
                row = self._conn.execute("SELECT COUNT(*) AS cnt FROM ingested").fetchone()
        return int(row["cnt"]) if row is not None else 0

    def reconciliation_counts(self, run_id: str) -> dict[str, int]:
        manifest = self.get_run(run_id)
        if manifest is not None:
            return {
                "ingested": manifest.n_ingested,
                "reports": manifest.n_reports,
                "dlq": manifest.n_dlq,
                "duplicates_skipped": manifest.n_duplicates_skipped,
            }
        return {
            "ingested": self.count_ingested(run_id),
            "reports": self.count_reports(),
            "dlq": self.count_dlq(),
            "duplicates_skipped": 0,
        }

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> AuditStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
