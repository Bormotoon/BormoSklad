"""Address storage slots, FEFO lot auto-pick, and serial/marking tracking validation."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

import sqlalchemy as sa
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.inventory.tables import warehouse_slots_table

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

ZERO_UUID = UUID("00000000-0000-0000-0000-000000000000")


class WarehouseSlotCreate(BaseModel):
    warehouse_id: UUID
    zone_name: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    barcode: str | None = Field(default=None, max_length=128)


class WarehouseSlotRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    warehouse_id: UUID
    zone_name: str
    name: str
    barcode: str | None


async def create_warehouse_slot(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: WarehouseSlotCreate,
) -> WarehouseSlotRead:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(warehouse_slots_table)
            .values(
                id=uuid7(),
                tenant_id=tenant_id,
                warehouse_id=payload.warehouse_id,
                zone_name=payload.zone_name,
                name=payload.name,
                barcode=payload.barcode,
            )
            .returning(*warehouse_slots_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
        assert row is not None
        return WarehouseSlotRead.model_validate(row)


async def list_warehouse_slots(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    warehouse_id: UUID,
) -> list[WarehouseSlotRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.select(warehouse_slots_table)
            .where(
                warehouse_slots_table.c.tenant_id == tenant_id,
                warehouse_slots_table.c.warehouse_id == warehouse_id,
            )
            .order_by(warehouse_slots_table.c.zone_name, warehouse_slots_table.c.name)
        )
        return [WarehouseSlotRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]


async def upsert_lot_slot_balance(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    lot_id: UUID | None,
    slot_id: UUID | None,
    qty_delta: Decimal,
) -> None:
    """Update `stock_lot_slot_balances` for lot + slot granularity."""
    eff_lot = lot_id or ZERO_UUID
    eff_slot = slot_id or ZERO_UUID
    await conn.execute(
        """
        INSERT INTO stock_lot_slot_balances (
            tenant_id, warehouse_id, assortment_id, lot_id, slot_id, stock_qty
        ) VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id, warehouse_id, assortment_id, lot_id, slot_id) DO UPDATE
        SET stock_qty = stock_lot_slot_balances.stock_qty + EXCLUDED.stock_qty
        """,
        (tenant_id, warehouse_id, assortment_id, eff_lot, eff_slot, qty_delta),
    )


async def upsert_lot_slot_balances_batch(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    entries: list[tuple[UUID, UUID, UUID | None, UUID | None, Decimal]],
) -> None:
    """Batch-update `stock_lot_slot_balances` for multiple (wh, item, lot, slot, delta) entries."""
    if not entries:
        return
    agg: dict[tuple[UUID, UUID, UUID, UUID], Decimal] = {}
    for wh_id, item_id, lot_id, slot_id, qty_delta in entries:
        key = (wh_id, item_id, lot_id or ZERO_UUID, slot_id or ZERO_UUID)
        agg[key] = agg.get(key, Decimal("0")) + qty_delta
    wh_ids: list[UUID] = []
    item_ids: list[UUID] = []
    lot_ids: list[UUID] = []
    slot_ids: list[UUID] = []
    deltas: list[Decimal] = []
    for (wh_id, item_id, l_id, s_id), delta in sorted(agg.items()):
        wh_ids.append(wh_id)
        item_ids.append(item_id)
        lot_ids.append(l_id)
        slot_ids.append(s_id)
        deltas.append(delta)
    await conn.execute(
        """
        INSERT INTO stock_lot_slot_balances (
            tenant_id, warehouse_id, assortment_id, lot_id, slot_id, stock_qty
        )
        SELECT %s, v.wh_id, v.item_id, v.lot_id, v.slot_id, v.qty_delta
        FROM UNNEST(%s::uuid[], %s::uuid[], %s::uuid[], %s::uuid[], %s::numeric[])
            AS v(wh_id, item_id, lot_id, slot_id, qty_delta)
        ON CONFLICT (tenant_id, warehouse_id, assortment_id, lot_id, slot_id) DO UPDATE
        SET stock_qty = stock_lot_slot_balances.stock_qty + EXCLUDED.stock_qty
        """,
        (tenant_id, wh_ids, item_ids, lot_ids, slot_ids, deltas),
    )


async def suggest_fefo_lots(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    requested_qty: Decimal,
) -> list[tuple[UUID | None, Decimal]]:
    """Auto-pick open lots in FEFO order (`expiry_date ASC NULLS LAST`)."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT f.lot_id, f.remaining_qty
            FROM fifo_cost_layers AS f
            LEFT JOIN assortment AS a ON a.tenant_id = f.tenant_id AND a.id = f.lot_id
            WHERE f.tenant_id = %s
              AND f.warehouse_id = %s
              AND f.assortment_id = %s
              AND f.remaining_qty > 0
              AND (f.lot_id IS NULL OR COALESCE(a.archived, FALSE) = FALSE)
            ORDER BY f.expiry_date ASC NULLS LAST,
                     f.receipt_moment ASC,
                     f.source_ledger_seq ASC
            """,
            (tenant_id, warehouse_id, assortment_id),
        )
        rows = await cur.fetchall()

    need = requested_qty
    picks: list[tuple[UUID | None, Decimal]] = []
    for r in rows:
        if need <= 0:
            break
        take = min(need, Decimal(r["remaining_qty"]))
        picks.append((r["lot_id"], take))
        need -= take
    return picks


async def validate_tracking_codes(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    assortment_id: UUID,
    tracking_type: str,
    direction: int,
    qty: Decimal,
    tracking_codes: list[str],
    warehouse_id: UUID | None = None,
) -> None:
    """Validate serial/marking code count, uniqueness, and balance for SERIAL/MARKING items."""
    if tracking_type not in ("SERIAL", "MARKING"):
        return
    if qty != int(qty):
        raise BormoSkladError("SERIAL/MARKING items require integer quantities", code=3040)
    expected = int(qty)
    if len(tracking_codes) != expected:
        raise BormoSkladError(
            f"Expected {expected} tracking codes for {tracking_type}, got {len(tracking_codes)}",
            code=3041,
        )
    if len(set(tracking_codes)) != len(tracking_codes):
        raise BormoSkladError("Duplicate tracking codes within document line", code=3042)

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT
                code,
                COALESCE(SUM(
                    CASE
                        WHEN d.doc_type IN ('supply', 'enter', 'salesreturn', 'retailsalesreturn')
                             AND (%s::uuid IS NULL OR d.warehouse_id = %s::uuid)
                        THEN 1
                        WHEN d.doc_type IN ('demand', 'loss', 'retaildemand', 'purchasereturn')
                             AND (%s::uuid IS NULL OR d.warehouse_id = %s::uuid)
                        THEN -1
                        WHEN d.doc_type = 'move'
                             AND %s::uuid IS NOT NULL
                             AND d.target_wh_id = %s::uuid
                        THEN 1
                        WHEN d.doc_type = 'move'
                             AND %s::uuid IS NOT NULL
                             AND d.warehouse_id = %s::uuid
                        THEN -1
                        ELSE 0
                    END
                ), 0) AS bal
            FROM document_lines AS dl
            JOIN documents AS d ON d.tenant_id = dl.tenant_id AND d.id = dl.document_id
            CROSS JOIN LATERAL unnest(dl.tracking_codes) AS code
            WHERE dl.tenant_id = %s
              AND dl.assortment_id = %s
              AND d.applicable = TRUE
              AND d.deleted_at IS NULL
              AND code = ANY(%s::text[])
            GROUP BY code
            """,
            (
                warehouse_id,
                warehouse_id,
                warehouse_id,
                warehouse_id,
                warehouse_id,
                warehouse_id,
                warehouse_id,
                warehouse_id,
                tenant_id,
                assortment_id,
                tracking_codes,
            ),
        )
        rows = await cur.fetchall()

    balances = {str(r["code"]): int(r["bal"]) for r in rows}
    if direction == 1:
        for code in tracking_codes:
            if balances.get(code, 0) != 0:
                raise BormoSkladError(
                    f"Tracking code {code} is already in active stock",
                    code=3043,
                )
    else:
        for code in tracking_codes:
            if balances.get(code, 0) != 1:
                raise BormoSkladError(
                    f"Tracking code {code} is not available in stock on warehouse",
                    code=3044,
                )
