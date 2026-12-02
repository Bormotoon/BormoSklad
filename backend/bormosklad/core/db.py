"""PostgreSQL 18+ async connection pool and mandatory tenant-scoped RLS transaction manager."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from psycopg_pool import AsyncConnectionPool

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from uuid import UUID

    from psycopg import AsyncConnection


def create_db_pool(
    conninfo: str,
    *,
    min_size: int = 2,
    max_size: int = 16,
) -> AsyncConnectionPool[AsyncConnection]:
    """Create a psycopg 3 async connection pool.

    Note: Caller must open/close the pool in application lifespan (`async with pool:`).
    """
    return AsyncConnectionPool(
        conninfo=conninfo,
        min_size=min_size,
        max_size=max_size,
        open=False,
    )


@asynccontextmanager
async def tenant_tx(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> AsyncGenerator[AsyncConnection]:
    """Open a PostgreSQL transaction scoped to `tenant_id` via `SET LOCAL` (PgBouncer-safe).

    Every business query MUST execute inside `tenant_tx` so FORCE ROW LEVEL SECURITY
    isolates rows without leaking session state across pooled connections.
    """
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "SELECT set_config('app.tenant_id', %s, true)",
            (str(tenant_id),),
        )
        yield conn
