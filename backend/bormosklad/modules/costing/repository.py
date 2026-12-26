"""SQLAlchemy Core + psycopg3 repository for FIFO/FEFO cost layers and checkpoints."""

from __future__ import annotations

from datetime import UTC
from typing import TYPE_CHECKING

import sqlalchemy as sa
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from sqlalchemy.dialects import postgresql

from bormosklad.core.db import execute_sa, fetch_one_sa
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.costing.schemas import CostLayerRead, MonthlyCheckpointRead
from bormosklad.modules.costing.tables import fifo_cost_layers_table, monthly_cost_checkpoints_table

if TYPE_CHECKING:
    from datetime import date, datetime
    from decimal import Decimal
    from uuid import UUID

    from psycopg import AsyncConnection

    from bormosklad.core.money import MinorMoney
else:
    from datetime import date


async def fetch_open_layers_for_update(
    conn: AsyncConnection,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    *,
    fefo: bool = False,
) -> list[CostLayerRead]:
    """Fetch open cost layers with `FOR UPDATE` in FIFO or FEFO order."""
    if fefo:
        # Exclude archived lot assortment rows when FEFO is active.
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT f.*
                FROM fifo_cost_layers AS f
                WHERE f.tenant_id = %s
                  AND f.warehouse_id = %s
                  AND f.assortment_id = %s
                  AND f.remaining_qty > 0
                ORDER BY f.expiry_date ASC NULLS LAST,
                         f.receipt_moment ASC,
                         f.source_ledger_seq ASC
                FOR UPDATE OF f
                """,
                (tenant_id, warehouse_id, assortment_id),
            )
            rows = await cur.fetchall()
            return [CostLayerRead.model_validate(r) for r in rows]

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT *
            FROM fifo_cost_layers
            WHERE tenant_id = %s
              AND warehouse_id = %s
              AND assortment_id = %s
              AND remaining_qty > 0
            ORDER BY receipt_moment ASC, source_ledger_seq ASC
            FOR UPDATE
            """,
            (tenant_id, warehouse_id, assortment_id),
        )
        rows = await cur.fetchall()
    return [CostLayerRead.model_validate(r) for r in rows]


async def insert_cost_layer(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    lot_id: UUID | None,
    expiry_date: date | None,
    source_ledger_seq: int,
    receipt_moment: datetime,
    initial_qty: Decimal,
    remaining_qty: Decimal,
    unit_cost_minor: MinorMoney,
    initial_cost_minor: MinorMoney | None = None,
    remaining_cost_minor: MinorMoney | None = None,
) -> CostLayerRead:
    """Insert a new FIFO/FEFO cost layer."""
    from bormosklad.core.money import QTY_SCALE, MinorMoney, qty_to_scaled_int

    init_cost = (
        initial_cost_minor
        if initial_cost_minor is not None
        else MinorMoney((qty_to_scaled_int(initial_qty) * int(unit_cost_minor)) // QTY_SCALE)
    )
    rem_cost = (
        remaining_cost_minor
        if remaining_cost_minor is not None
        else MinorMoney((qty_to_scaled_int(remaining_qty) * int(unit_cost_minor)) // QTY_SCALE)
    )
    stmt = (
        sa.insert(fifo_cost_layers_table)
        .values(
            id=uuid7(),
            tenant_id=tenant_id,
            warehouse_id=warehouse_id,
            assortment_id=assortment_id,
            lot_id=lot_id,
            expiry_date=expiry_date,
            source_ledger_seq=source_ledger_seq,
            receipt_moment=receipt_moment,
            initial_qty=initial_qty,
            remaining_qty=remaining_qty,
            unit_cost_minor=unit_cost_minor,
            initial_cost_minor=init_cost,
            remaining_cost_minor=rem_cost,
        )
        .returning(*fifo_cost_layers_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return CostLayerRead.model_validate(row)


async def update_layer_remaining_qty(
    conn: AsyncConnection,
    tenant_id: UUID,
    layer_id: UUID,
    remaining_qty: Decimal,
) -> None:
    """Update remaining_qty on an open FIFO/FEFO layer."""
    stmt = (
        sa.update(fifo_cost_layers_table)
        .where(
            fifo_cost_layers_table.c.tenant_id == tenant_id,
            fifo_cost_layers_table.c.id == layer_id,
        )
        .values(remaining_qty=remaining_qty)
    )
    await execute_sa(conn, stmt)


async def update_layer_remaining_qtys_batch(
    conn: AsyncConnection,
    tenant_id: UUID,
    updates: list[tuple[UUID, Decimal, MinorMoney]],
) -> None:
    """Batch-update remaining_qty & remaining_cost_minor for multiple FIFO/FEFO layers."""
    if not updates:
        return
    layer_ids = [lid for lid, _, _ in updates]
    qtys = [qty for _, qty, _ in updates]
    costs = [int(c) for _, _, c in updates]
    await conn.execute(
        """
        UPDATE fifo_cost_layers AS f
        SET remaining_qty = v.remaining_qty,
            remaining_cost_minor = v.remaining_cost_minor
        FROM UNNEST(%s::uuid[], %s::numeric[], %s::bigint[])
            AS v(id, remaining_qty, remaining_cost_minor)
        WHERE f.tenant_id = %s AND f.id = v.id
        """,
        (layer_ids, qtys, costs, tenant_id),
    )


async def delete_layers_for_sku(
    conn: AsyncConnection,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
) -> None:
    """Delete all FIFO layers for `(warehouse_id, assortment_id)` before checkpoint rebuild."""
    stmt = sa.delete(fifo_cost_layers_table).where(
        fifo_cost_layers_table.c.tenant_id == tenant_id,
        fifo_cost_layers_table.c.warehouse_id == warehouse_id,
        fifo_cost_layers_table.c.assortment_id == assortment_id,
    )
    await execute_sa(conn, stmt)


async def upsert_monthly_checkpoint(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    checkpoint_month: date,
    balance_qty: Decimal,
    balance_cost_minor: MinorMoney,
    open_layers_state: list[dict[str, object]],
    cutoff_moment: datetime,
    cutoff_seq_id: int,
    is_dirty: bool = False,
    last_outward_unit_cost_minor: MinorMoney | None = None,
) -> None:
    """Insert or update a monthly cost checkpoint."""
    last_uc = int(last_outward_unit_cost_minor) if last_outward_unit_cost_minor is not None else 0
    stmt = (
        postgresql.insert(monthly_cost_checkpoints_table)
        .values(
            tenant_id=tenant_id,
            warehouse_id=warehouse_id,
            assortment_id=assortment_id,
            checkpoint_month=checkpoint_month,
            balance_qty=balance_qty,
            balance_cost_minor=balance_cost_minor,
            open_layers_state=Jsonb(open_layers_state),
            cutoff_moment=cutoff_moment,
            cutoff_seq_id=cutoff_seq_id,
            is_dirty=is_dirty,
            last_outward_unit_cost_minor=last_uc,
        )
        .on_conflict_do_update(
            index_elements=["tenant_id", "warehouse_id", "assortment_id", "checkpoint_month"],
            set_={
                "balance_qty": balance_qty,
                "balance_cost_minor": balance_cost_minor,
                "open_layers_state": Jsonb(open_layers_state),
                "cutoff_moment": cutoff_moment,
                "cutoff_seq_id": cutoff_seq_id,
                "is_dirty": is_dirty,
                "last_outward_unit_cost_minor": last_uc,
            },
        )
    )
    await execute_sa(conn, stmt)


async def get_latest_clean_checkpoint(
    conn: AsyncConnection,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    before_moment: datetime,
) -> MonthlyCheckpointRead | None:
    """Find the nearest clean (`is_dirty = FALSE`) checkpoint strictly before `before_moment`."""
    stmt = (
        sa.select(monthly_cost_checkpoints_table)
        .where(
            monthly_cost_checkpoints_table.c.tenant_id == tenant_id,
            monthly_cost_checkpoints_table.c.warehouse_id == warehouse_id,
            monthly_cost_checkpoints_table.c.assortment_id == assortment_id,
            monthly_cost_checkpoints_table.c.cutoff_moment < before_moment,
            monthly_cost_checkpoints_table.c.is_dirty.is_(False),
        )
        .order_by(
            monthly_cost_checkpoints_table.c.cutoff_moment.desc(),
            monthly_cost_checkpoints_table.c.cutoff_seq_id.desc(),
        )
        .limit(1)
    )
    row = await fetch_one_sa(conn, stmt)
    return MonthlyCheckpointRead.model_validate(row) if row is not None else None


async def mark_checkpoints_dirty_from(
    conn: AsyncConnection,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    from_moment: datetime,
) -> None:
    """Mark checkpoints with cutoff_moment >= from_moment or month >= from_moment's month dirty."""
    utc_date = from_moment.astimezone(UTC).date()
    from_month = date(utc_date.year, utc_date.month, 1)
    stmt = (
        sa.update(monthly_cost_checkpoints_table)
        .where(
            monthly_cost_checkpoints_table.c.tenant_id == tenant_id,
            monthly_cost_checkpoints_table.c.warehouse_id == warehouse_id,
            monthly_cost_checkpoints_table.c.assortment_id == assortment_id,
            sa.or_(
                monthly_cost_checkpoints_table.c.cutoff_moment >= from_moment,
                monthly_cost_checkpoints_table.c.checkpoint_month >= from_month,
            ),
        )
        .values(is_dirty=True)
    )
    await execute_sa(conn, stmt)
