"""Service layer for catalog (warehouses and assortment)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bormosklad.core.db import tenant_tx
from bormosklad.modules.catalog import repository

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from bormosklad.modules.catalog.schemas import (
        AssortmentCreate,
        AssortmentRead,
        AssortmentUpdate,
        WarehouseCreate,
        WarehouseRead,
        WarehouseUpdate,
    )


async def create_warehouse(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: WarehouseCreate,
) -> WarehouseRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.insert_warehouse(conn, tenant_id, payload)


async def get_warehouse(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    warehouse_id: UUID,
) -> WarehouseRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.get_warehouse_by_id(conn, tenant_id, warehouse_id)


async def list_warehouses(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    include_archived: bool = False,
) -> list[WarehouseRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.list_warehouses(
            conn,
            tenant_id,
            include_archived=include_archived,
        )


async def update_warehouse(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    warehouse_id: UUID,
    payload: WarehouseUpdate,
) -> WarehouseRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.update_warehouse(conn, tenant_id, warehouse_id, payload)


async def create_assortment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: AssortmentCreate,
) -> AssortmentRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.insert_assortment(conn, tenant_id, payload)


async def get_assortment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    assortment_id: UUID,
) -> AssortmentRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.get_assortment_by_id(conn, tenant_id, assortment_id)


async def list_assortment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    kind: str | None = None,
    include_archived: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> list[AssortmentRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.list_assortment(
            conn,
            tenant_id,
            kind=kind,
            include_archived=include_archived,
            limit=limit,
            offset=offset,
        )


async def update_assortment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    assortment_id: UUID,
    payload: AssortmentUpdate,
) -> AssortmentRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.update_assortment(conn, tenant_id, assortment_id, payload)
