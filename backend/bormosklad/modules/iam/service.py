"""Service layer for IAM (tenants and departments)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bormosklad.core.db import tenant_tx
from bormosklad.modules.iam import repository

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from bormosklad.modules.iam.schemas import (
        DepartmentCreate,
        DepartmentRead,
        TenantCreate,
        TenantRead,
    )


async def create_tenant(
    pool: AsyncConnectionPool[AsyncConnection],
    payload: TenantCreate,
) -> TenantRead:
    """Create a new tenant."""
    async with pool.connection() as conn, conn.transaction():
        return await repository.insert_tenant(conn, payload)


async def get_tenant(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> TenantRead | None:
    """Retrieve a tenant by ID."""
    async with pool.connection() as conn, conn.transaction():
        return await repository.get_tenant_by_id(conn, tenant_id)


async def create_department(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: DepartmentCreate,
) -> DepartmentRead:
    """Create a department inside a tenant-scoped RLS transaction."""
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.insert_department(conn, tenant_id, payload)


async def get_department(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    department_id: UUID,
) -> DepartmentRead | None:
    """Retrieve a department inside a tenant-scoped RLS transaction."""
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.get_department_by_id(conn, tenant_id, department_id)


async def list_departments(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    include_archived: bool = False,
) -> list[DepartmentRead]:
    """List departments inside a tenant-scoped RLS transaction."""
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.list_departments(
            conn,
            tenant_id,
            include_archived=include_archived,
        )


async def get_tenant_by_id(
    conn: AsyncConnection,
    tenant_id: UUID,
) -> TenantRead | None:
    """Retrieve a tenant by ID inside an active connection."""
    return await repository.get_tenant_by_id(conn, tenant_id)


async def get_tenant_by_slug(
    conn: AsyncConnection,
    slug: str,
) -> TenantRead | None:
    """Retrieve a tenant by slug inside an active connection."""
    return await repository.get_tenant_by_slug(conn, slug)
