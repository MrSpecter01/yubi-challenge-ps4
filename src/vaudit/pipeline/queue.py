"""Partitioned async work queue for VAudit."""

from __future__ import annotations

import asyncio
import datetime as dt
import zlib
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from vaudit.contracts.models import CallRecord


@dataclass(frozen=True, slots=True)
class WorkItem:
    """Single unit of work enqueued for pipeline execution."""

    raw_ref: str
    payload: str | dict[str, Any] | CallRecord
    call_id_hint: str | None = None
    ingested_at: dt.datetime | None = None


@runtime_checkable
class WorkQueue(Protocol):
    """Queue interface supporting partitioned dispatch and worker consumption."""

    @property
    def num_partitions(self) -> int: ...

    def partition_for(self, key: str) -> int: ...

    async def put(self, item: WorkItem) -> int: ...

    async def get(self, partition: int) -> WorkItem | None: ...

    def task_done(self, partition: int) -> None: ...

    async def close(self) -> None: ...


class AsyncPartitionedQueue:
    """N-partition asyncio.Queue routed by deterministic hash(call_id) % N."""

    def __init__(self, num_partitions: int = 8) -> None:
        if num_partitions < 1:
            raise ValueError(f"num_partitions must be >= 1, got {num_partitions}")
        self._num_partitions = num_partitions
        self._queues: list[asyncio.Queue[WorkItem | None]] = [
            asyncio.Queue() for _ in range(num_partitions)
        ]

    @property
    def num_partitions(self) -> int:
        return self._num_partitions

    def partition_for(self, key: str) -> int:
        """Map call_id (or raw_ref fallback) deterministically to a worker partition."""
        return zlib.crc32(key.encode("utf-8")) % self._num_partitions

    async def put(self, item: WorkItem) -> int:
        key = item.call_id_hint or item.raw_ref
        part = self.partition_for(key)
        await self._queues[part].put(item)
        return part

    async def get(self, partition: int) -> WorkItem | None:
        return await self._queues[partition].get()

    def task_done(self, partition: int) -> None:
        self._queues[partition].task_done()

    async def close(self) -> None:
        """Signal all partition workers to drain and exit."""
        for q in self._queues:
            await q.put(None)
