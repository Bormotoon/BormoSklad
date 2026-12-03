"""Transactional outbox helper for enqueueing Procrastinate jobs on a psycopg3 connection."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from psycopg import errors as pg_errors
from psycopg.types.json import Jsonb

if TYPE_CHECKING:
    from datetime import datetime

    from psycopg import AsyncConnection


async def enqueue_task(
    conn: AsyncConnection,
    *,
    queue_name: str,
    task_name: str,
    args: dict[str, Any],
    lock: str | None = None,
    queueing_lock: str | None = None,
    priority: int = 0,
    scheduled_at: datetime | None = None,
) -> int | None:
    """Enqueue a Procrastinate job inside the caller's active PostgreSQL transaction.

    If `queueing_lock` is already queued in `todo` state, deduplicates safely and returns None.
    """
    try:
        async with conn.transaction():
            cur = await conn.execute(
                """
                SELECT procrastinate_defer_jobs_v2(
                    ARRAY[
                        ROW(
                            %s::varchar,
                            %s::varchar,
                            %s::integer,
                            %s::text,
                            %s::text,
                            %s::jsonb,
                            %s::timestamptz,
                            'mutex'::procrastinate_lock_mode
                        )::procrastinate_job_to_defer_v2
                    ]
                )
                """,
                (queue_name, task_name, priority, lock, queueing_lock, Jsonb(args), scheduled_at),
            )
            row = await cur.fetchone()
            if row is not None and row[0]:
                return int(row[0][0])
            return None
    except pg_errors.UniqueViolation:
        # Another job with the same queueing_lock is already pending in `todo`.
        return None
