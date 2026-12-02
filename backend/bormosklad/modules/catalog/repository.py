"""SQLAlchemy Core + psycopg3 repository for warehouses and assortment."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from psycopg.types.json import Jsonb

from bormosklad.core.db import fetch_all_sa, fetch_one_sa
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    AssortmentRead,
    AssortmentUpdate,
    WarehouseCreate,
    WarehouseRead,
    WarehouseUpdate,
)
from bormosklad.modules.catalog.tables import assortment_table, warehouses_table

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection


async def insert_warehouse(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: WarehouseCreate,
) -> WarehouseRead:
    """Insert a warehouse inside `tenant_tx`."""
    wh_id = uuid7()
    stmt = (
        sa.insert(warehouses_table)
        .values(
            id=wh_id,
            tenant_id=tenant_id,
            name=payload.name,
            code=payload.code,
            address_storage=payload.address_storage,
            archived=payload.archived,
        )
        .returning(*warehouses_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return WarehouseRead.model_validate(row)


async def get_warehouse_by_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    warehouse_id: UUID,
) -> WarehouseRead | None:
    """Fetch a warehouse by ID."""
    stmt = sa.select(warehouses_table).where(
        warehouses_table.c.tenant_id == tenant_id,
        warehouses_table.c.id == warehouse_id,
    )
    row = await fetch_one_sa(conn, stmt)
    return WarehouseRead.model_validate(row) if row is not None else None


async def list_warehouses(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    include_archived: bool = False,
) -> list[WarehouseRead]:
    """List warehouses for a tenant."""
    stmt = sa.select(warehouses_table).where(warehouses_table.c.tenant_id == tenant_id)
    if not include_archived:
        stmt = stmt.where(warehouses_table.c.archived.is_(False))
    stmt = stmt.order_by(warehouses_table.c.id)
    rows = await fetch_all_sa(conn, stmt)
    return [WarehouseRead.model_validate(r) for r in rows]


async def update_warehouse(
    conn: AsyncConnection,
    tenant_id: UUID,
    warehouse_id: UUID,
    payload: WarehouseUpdate,
) -> WarehouseRead | None:
    """Update a warehouse honoring `model_fields_set` (omitted vs explicit null)."""
    values: dict[str, Any] = {}
    for field in payload.model_fields_set:
        values[field] = getattr(payload, field)
    if not values:
        return await get_warehouse_by_id(conn, tenant_id, warehouse_id)

    stmt = (
        sa.update(warehouses_table)
        .where(
            warehouses_table.c.tenant_id == tenant_id,
            warehouses_table.c.id == warehouse_id,
        )
        .values(**values)
        .returning(*warehouses_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    return WarehouseRead.model_validate(row) if row is not None else None


async def get_assortment_by_sync_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    sync_id: UUID,
) -> AssortmentRead | None:
    """Fetch an assortment item by `(tenant_id, sync_id)` for idempotent POST."""
    stmt = sa.select(assortment_table).where(
        assortment_table.c.tenant_id == tenant_id,
        assortment_table.c.sync_id == sync_id,
    )
    row = await fetch_one_sa(conn, stmt)
    return AssortmentRead.model_validate(row) if row is not None else None


async def insert_assortment(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: AssortmentCreate,
) -> AssortmentRead:
    """Insert an assortment item, returning the existing row if `sync_id` already exists."""
    if payload.sync_id is not None:
        existing = await get_assortment_by_sync_id(conn, tenant_id, payload.sync_id)
        if existing is not None:
            return existing

    item_id = uuid7()
    now = datetime.now(UTC)
    stmt = (
        sa.insert(assortment_table)
        .values(
            id=item_id,
            tenant_id=tenant_id,
            kind=payload.kind,
            parent_id=payload.parent_id,
            folder_id=payload.folder_id,
            name=payload.name,
            code=payload.code,
            article=payload.article,
            external_code=payload.external_code,
            sync_id=payload.sync_id,
            uom_code=payload.uom_code,
            weight_grams=payload.weight_grams,
            volume_ml=payload.volume_ml,
            buy_price_minor=payload.buy_price_minor,
            sale_prices=Jsonb(payload.sale_prices),
            barcodes=Jsonb(payload.barcodes),
            tracking_type=payload.tracking_type,
            lot_label=payload.lot_label,
            expiry_date=payload.expiry_date,
            bundle_overhead_minor=payload.bundle_overhead_minor,
            attributes_json=Jsonb(payload.attributes_json),
            owner_id=payload.owner_id,
            department_id=payload.department_id,
            shared=payload.shared,
            archived=payload.archived,
            updated_at=now,
        )
        .returning(*assortment_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return AssortmentRead.model_validate(row)


async def get_assortment_by_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    assortment_id: UUID,
) -> AssortmentRead | None:
    """Fetch an assortment item by ID."""
    stmt = sa.select(assortment_table).where(
        assortment_table.c.tenant_id == tenant_id,
        assortment_table.c.id == assortment_id,
    )
    row = await fetch_one_sa(conn, stmt)
    return AssortmentRead.model_validate(row) if row is not None else None


async def list_assortment(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    kind: str | None = None,
    include_archived: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> list[AssortmentRead]:
    """List assortment items for a tenant."""
    stmt = sa.select(assortment_table).where(assortment_table.c.tenant_id == tenant_id)
    if kind is not None:
        stmt = stmt.where(assortment_table.c.kind == kind)
    if not include_archived:
        stmt = stmt.where(assortment_table.c.archived.is_(False))
    stmt = stmt.order_by(assortment_table.c.id).limit(limit).offset(offset)
    rows = await fetch_all_sa(conn, stmt)
    return [AssortmentRead.model_validate(r) for r in rows]


async def update_assortment(
    conn: AsyncConnection,
    tenant_id: UUID,
    assortment_id: UUID,
    payload: AssortmentUpdate,
) -> AssortmentRead | None:
    """Update an assortment item honoring `model_fields_set`."""
    jsonb_fields = {"sale_prices", "barcodes", "attributes_json"}
    values: dict[str, Any] = {}
    for field in payload.model_fields_set:
        val = getattr(payload, field)
        if field in jsonb_fields and val is not None:
            values[field] = Jsonb(val)
        else:
            values[field] = val

    if not values:
        return await get_assortment_by_id(conn, tenant_id, assortment_id)

    values["updated_at"] = datetime.now(UTC)
    stmt = (
        sa.update(assortment_table)
        .where(
            assortment_table.c.tenant_id == tenant_id,
            assortment_table.c.id == assortment_id,
        )
        .values(**values)
        .returning(*assortment_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    return AssortmentRead.model_validate(row) if row is not None else None
