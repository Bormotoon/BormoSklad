"""PostgreSQL 18+ async connection pool and mandatory tenant-scoped RLS transaction manager."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, LiteralString, cast

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.dialects import postgresql

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from uuid import UUID

    from psycopg import AsyncConnection
    from sqlalchemy.sql.elements import ClauseElement

_PG_DIALECT = postgresql.dialect(paramstyle="pyformat")


def compile_sa(stmt: ClauseElement) -> tuple[LiteralString, dict[str, Any]]:
    """Compile a SQLAlchemy Core statement into psycopg3 pyformat SQL + params."""
    compiled = stmt.compile(dialect=_PG_DIALECT)
    params: dict[str, Any] = dict(compiled.params or {})
    return cast("LiteralString", str(compiled)), params


async def execute_sa(conn: AsyncConnection, stmt: ClauseElement) -> int:
    """Execute a SQLAlchemy Core statement and return affected row count."""
    sql, params = compile_sa(stmt)
    cur = await conn.execute(sql, params)
    return cur.rowcount


async def fetch_one_sa(conn: AsyncConnection, stmt: ClauseElement) -> dict[str, Any] | None:
    """Execute a SQLAlchemy Core statement and return a single dict row or None."""
    sql, params = compile_sa(stmt)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        return await cur.fetchone()


async def fetch_all_sa(conn: AsyncConnection, stmt: ClauseElement) -> list[dict[str, Any]]:
    """Execute a SQLAlchemy Core statement and return all rows as dicts."""
    sql, params = compile_sa(stmt)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(sql, params)
        return await cur.fetchall()


def create_db_pool(
    conninfo: str,
    *,
    min_size: int = 2,
    max_size: int = 16,
    prepare_threshold: int | None = None,
) -> AsyncConnectionPool[AsyncConnection]:
    """Create a psycopg 3 async connection pool.

    Note: Caller must open/close the pool in application lifespan (`async with pool:`).
    `prepare_threshold=None` disables server-side prepared statements (PgBouncer safe).
    In psycopg 3, `0` forces immediate prepare on the first execution (do NOT use 0 to disable).
    """
    return AsyncConnectionPool(
        conninfo=conninfo,
        min_size=min_size,
        max_size=max_size,
        kwargs={"prepare_threshold": prepare_threshold},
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
