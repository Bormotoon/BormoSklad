"""Monthly cost checkpoint snapshotter and clean-checkpoint lookup."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from psycopg.rows import dict_row

from bormosklad.core.money import MinorMoney, qty_to_scaled_int
from bormosklad.modules.costing import repository

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection

    from bormosklad.modules.costing.schemas import MonthlyCheckpointRead


def month_start_utc(d: date) -> date:
    """Return the 1st of the month for `d`."""
    return date(d.year, d.month, 1)


async def find_clean_checkpoint_before(
    conn: AsyncConnection,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    recalc_from: datetime,
) -> MonthlyCheckpointRead | None:
    """Return the nearest clean checkpoint on or before `recalc_from`'s month."""
    return await repository.get_latest_clean_checkpoint(
        conn,
        tenant_id,
        warehouse_id,
        assortment_id,
        month_start_utc(recalc_from.astimezone(UTC).date()),
    )


async def generate_monthly_checkpoint(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    checkpoint_month: date,
) -> None:
    """Snapshot current open FIFO layers and balance for `(warehouse_id, assortment_id)`."""
    month_date = month_start_utc(checkpoint_month)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT stock_qty, total_cost_minor
            FROM stock_balances
            WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
            """,
            (tenant_id, warehouse_id, assortment_id),
        )
        bal_row = await cur.fetchone()
        balance_qty = Decimal(bal_row["stock_qty"]) if bal_row else Decimal("0")
        balance_cost = MinorMoney(int(bal_row["total_cost_minor"])) if bal_row else MinorMoney(0)

        await cur.execute(
            """
            SELECT source_ledger_seq, receipt_moment, remaining_qty, unit_cost_minor, expiry_date
            FROM fifo_cost_layers
            WHERE tenant_id = %s
              AND warehouse_id = %s
              AND assortment_id = %s
              AND remaining_qty > 0
            ORDER BY receipt_moment ASC, source_ledger_seq ASC
            """,
            (tenant_id, warehouse_id, assortment_id),
        )
        layer_rows = await cur.fetchall()

    open_layers_state: list[dict[str, Any]] = [
        {
            "layer_seq": int(r["source_ledger_seq"]),
            "receipt_ts_micros": int(r["receipt_moment"].timestamp() * 1_000_000),
            "remaining_qty_scaled": qty_to_scaled_int(Decimal(r["remaining_qty"])),
            "unit_cost_minor": int(r["unit_cost_minor"]),
            "expiry_date_days": (
                (r["expiry_date"] - date(1970, 1, 1)).days if r["expiry_date"] is not None else None
            ),
        }
        for r in layer_rows
    ]

    await repository.upsert_monthly_checkpoint(
        conn,
        tenant_id=tenant_id,
        warehouse_id=warehouse_id,
        assortment_id=assortment_id,
        checkpoint_month=month_date,
        balance_qty=balance_qty,
        balance_cost_minor=balance_cost,
        open_layers_state=open_layers_state,
        is_dirty=False,
    )
