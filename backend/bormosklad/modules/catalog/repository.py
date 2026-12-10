"""SQLAlchemy Core + psycopg3 repository for warehouses and assortment."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from sqlalchemy.dialects.postgresql import insert as pg_insert

from bormosklad.core.db import execute_sa, fetch_all_sa, fetch_one_sa
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    AssortmentRead,
    AssortmentUpdate,
    BundleComponentInput,
    BundleComponentRead,
    WarehouseCreate,
    WarehouseRead,
    WarehouseUpdate,
)
from bormosklad.modules.catalog.tables import (
    assortment_table,
    bundle_components_table,
    warehouses_table,
)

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
            description=payload.description,
            address_storage=payload.address_storage,
            is_fbo_mirror=payload.is_fbo_mirror,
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
    values_dict = {
        "id": item_id,
        "tenant_id": tenant_id,
        "kind": payload.kind,
        "parent_id": payload.parent_id,
        "folder_id": payload.folder_id,
        "name": payload.name,
        "code": payload.code,
        "article": payload.article,
        "external_code": payload.external_code,
        "sync_id": payload.sync_id,
        "uom_code": payload.uom_code,
        "weight_grams": payload.weight_grams,
        "volume_ml": payload.volume_ml,
        "buy_price_minor": payload.buy_price_minor,
        "sale_prices": Jsonb(payload.sale_prices),
        "barcodes": Jsonb(payload.barcodes),
        "tracking_type": payload.tracking_type,
        "lot_label": payload.lot_label,
        "expiry_date": payload.expiry_date,
        "bundle_overhead_minor": payload.bundle_overhead_minor,
        "attributes_json": Jsonb(payload.attributes_json),
        "owner_id": payload.owner_id,
        "department_id": payload.department_id,
        "shared": payload.shared,
        "archived": payload.archived,
        "updated_at": now,
    }
    if payload.sync_id is not None:
        stmt = (
            pg_insert(assortment_table)
            .values(**values_dict)
            .on_conflict_do_nothing(index_elements=["tenant_id", "sync_id"])
            .returning(*assortment_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
        if row is None:
            existing = await get_assortment_by_sync_id(conn, tenant_id, payload.sync_id)
            assert existing is not None
            return existing
    else:
        stmt = sa.insert(assortment_table).values(**values_dict).returning(*assortment_table.c)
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


async def find_assortment_by_barcode(
    conn: AsyncConnection,
    tenant_id: UUID,
    barcode: str,
) -> list[AssortmentRead]:
    """Search assortment items matching a barcode value (EAN-13, Code128, GS1)."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT *
            FROM assortment
            WHERE tenant_id = %s
              AND archived = FALSE
              AND EXISTS (
                  SELECT 1
                  FROM jsonb_array_elements(barcodes) AS bc
                  WHERE bc->>'value' = %s
                     OR bc->>'ean13' = %s
                     OR bc->>'code128' = %s
                     OR bc->>'gtin' = %s
              )
            ORDER BY id
            """,
            (tenant_id, barcode, barcode, barcode, barcode),
        )
        rows = await cur.fetchall()
    return [AssortmentRead.model_validate(r) for r in rows]


async def get_bundle_components(
    conn: AsyncConnection,
    tenant_id: UUID,
    bundle_id: UUID,
) -> list[BundleComponentRead]:
    """Fetch components of a bundle."""
    stmt = (
        sa.select(bundle_components_table)
        .where(
            bundle_components_table.c.tenant_id == tenant_id,
            bundle_components_table.c.bundle_id == bundle_id,
        )
        .order_by(bundle_components_table.c.component_id)
    )
    rows = await fetch_all_sa(conn, stmt)
    return [BundleComponentRead.model_validate(r) for r in rows]


async def get_bundle_components_batch(
    conn: AsyncConnection,
    tenant_id: UUID,
    bundle_ids: list[UUID],
) -> dict[UUID, list[BundleComponentRead]]:
    """Fetch components for multiple bundles in one query."""
    if not bundle_ids:
        return {}
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT tenant_id, bundle_id, component_id, quantity
            FROM bundle_components
            WHERE tenant_id = %s AND bundle_id = ANY(%s)
            ORDER BY bundle_id, component_id
            """,
            (tenant_id, bundle_ids),
        )
        rows = await cur.fetchall()
    out: dict[UUID, list[BundleComponentRead]] = {bid: [] for bid in bundle_ids}
    for r in rows:
        comp = BundleComponentRead.model_validate(r)
        out.setdefault(comp.bundle_id, []).append(comp)
    return out


async def set_bundle_components(
    conn: AsyncConnection,
    tenant_id: UUID,
    bundle_id: UUID,
    components: list[BundleComponentInput],
) -> list[BundleComponentRead]:
    """Replace bundle components enforcing max-50, no SERIAL/MARKING, and post-movement lock."""
    if len(components) > 50:
        raise BormoSkladError("Bundle cannot contain more than 50 components", code=3010)

    bundle = await get_assortment_by_id(conn, tenant_id, bundle_id)
    if bundle is None or bundle.kind != "bundle":
        raise BormoSkladError(f"Assortment {bundle_id} is not a bundle", code=3012)

    cur = await conn.execute(
        """
        SELECT 1
        FROM document_lines AS dl
        JOIN documents AS d
          ON d.tenant_id = dl.tenant_id AND d.id = dl.document_id
        WHERE dl.tenant_id = %s
          AND dl.assortment_id = %s
          AND d.deleted_at IS NULL
          AND (
              d.applicable = TRUE
              OR EXISTS (
                  SELECT 1 FROM stock_ledger AS sl
                  WHERE sl.tenant_id = dl.tenant_id AND sl.orig_doc_line_id = dl.id
              )
          )
        LIMIT 1
        """,
        (tenant_id, bundle_id),
    )
    if await cur.fetchone() is not None:
        raise BormoSkladError(
            "Bundle composition is locked after the first warehouse operation",
            code=3011,
        )

    if components:
        if any(c.component_id == bundle_id for c in components):
            raise BormoSkladError("Bundle cannot contain itself", code=3015)
        comp_ids = [c.component_id for c in components]
        if len(set(comp_ids)) != len(comp_ids):
            raise BormoSkladError("Duplicate component_id in bundle components", code=3016)
        async with conn.cursor(row_factory=dict_row) as ccur:
            await ccur.execute(
                """
                SELECT id, kind, tracking_type
                FROM assortment
                WHERE tenant_id = %s AND id = ANY(%s)
                """,
                (tenant_id, comp_ids),
            )
            found = {
                row["id"]: (row["kind"], row["tracking_type"]) for row in await ccur.fetchall()
            }
        for comp in components:
            if comp.component_id not in found:
                raise BormoSkladError(f"Component {comp.component_id} not found", code=3012)
            comp_kind, comp_tracking = found[comp.component_id]
            if comp_kind == "bundle":
                raise BormoSkladError(
                    f"Component {comp.component_id} cannot be a nested bundle",
                    code=3015,
                )
            if comp_tracking in ("SERIAL", "MARKING"):
                raise BormoSkladError(
                    f"Component {comp.component_id} has forbidden tracking_type "
                    f"{comp_tracking} for bundles",
                    code=3013,
                )

    del_stmt = sa.delete(bundle_components_table).where(
        bundle_components_table.c.tenant_id == tenant_id,
        bundle_components_table.c.bundle_id == bundle_id,
    )
    await execute_sa(conn, del_stmt)

    if not components:
        return []

    ins_stmt = (
        sa.insert(bundle_components_table)
        .values(
            [
                {
                    "tenant_id": tenant_id,
                    "bundle_id": bundle_id,
                    "component_id": c.component_id,
                    "quantity": c.quantity,
                }
                for c in components
            ]
        )
        .returning(*bundle_components_table.c)
    )
    rows = await fetch_all_sa(conn, ins_stmt)
    return [BundleComponentRead.model_validate(r) for r in rows]
