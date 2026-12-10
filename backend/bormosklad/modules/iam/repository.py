"""SQLAlchemy Core + psycopg3 repository for IAM entities."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from psycopg.types.json import Jsonb

from bormosklad.core.db import fetch_all_sa, fetch_one_sa
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.iam.schemas import (
    DepartmentCreate,
    DepartmentRead,
    TenantCreate,
    TenantRead,
)
from bormosklad.modules.iam.tables import departments_table, tenants_table

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection


async def insert_tenant(conn: AsyncConnection, payload: TenantCreate) -> TenantRead:
    """Insert a new tenant row via SECURITY DEFINER onboarding helper."""
    tenant_id = uuid7()
    now = datetime.now(UTC)
    cur = await conn.execute(
        """
        SELECT id, slug, name, timezone, base_currency,
               costing_method, stock_policy, trash_enabled,
               closed_periods, created_at
        FROM fn_create_tenant(
            %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s
        )
        """,
        (
            tenant_id,
            payload.slug,
            payload.name,
            payload.timezone,
            payload.base_currency,
            payload.costing_method,
            payload.stock_policy,
            payload.trash_enabled,
            Jsonb({}),
            now,
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    cols = (
        "id",
        "slug",
        "name",
        "timezone",
        "base_currency",
        "costing_method",
        "stock_policy",
        "trash_enabled",
        "closed_periods",
        "created_at",
    )
    return TenantRead.model_validate(dict(zip(cols, row, strict=True)))


async def get_tenant_by_id(conn: AsyncConnection, tenant_id: UUID) -> TenantRead | None:
    """Fetch a tenant by primary key."""
    stmt = sa.select(tenants_table).where(tenants_table.c.id == tenant_id)
    row = await fetch_one_sa(conn, stmt)
    return TenantRead.model_validate(row) if row is not None else None


async def get_tenant_by_slug(conn: AsyncConnection, slug: str) -> TenantRead | None:
    """Fetch a tenant by unique slug."""
    stmt = sa.select(tenants_table).where(tenants_table.c.slug == slug)
    row = await fetch_one_sa(conn, stmt)
    return TenantRead.model_validate(row) if row is not None else None


async def insert_department(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: DepartmentCreate,
) -> DepartmentRead:
    """Insert a department inside an active `tenant_tx`."""
    dept_id = uuid7()
    stmt = (
        sa.insert(departments_table)
        .values(
            id=dept_id,
            tenant_id=tenant_id,
            name=payload.name,
            external_code=payload.external_code,
            archived=payload.archived,
        )
        .returning(*departments_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return DepartmentRead.model_validate(row)


async def get_department_by_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    department_id: UUID,
) -> DepartmentRead | None:
    """Fetch a department by ID within `tenant_tx`."""
    stmt = sa.select(departments_table).where(
        departments_table.c.tenant_id == tenant_id,
        departments_table.c.id == department_id,
    )
    row = await fetch_one_sa(conn, stmt)
    return DepartmentRead.model_validate(row) if row is not None else None


async def list_departments(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    include_archived: bool = False,
) -> list[DepartmentRead]:
    """List departments for a tenant within `tenant_tx`."""
    stmt = sa.select(departments_table).where(departments_table.c.tenant_id == tenant_id)
    if not include_archived:
        stmt = stmt.where(departments_table.c.archived.is_(False))
    stmt = stmt.order_by(departments_table.c.id)
    rows = await fetch_all_sa(conn, stmt)
    return [DepartmentRead.model_validate(r) for r in rows]
