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


_EPOCH_DT = datetime(1970, 1, 1, tzinfo=UTC)


def _dt_to_micros(dt: datetime) -> int:
    delta = dt.astimezone(UTC) - _EPOCH_DT
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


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
    """Return the nearest clean checkpoint strictly before `recalc_from`."""
    return await repository.get_latest_clean_checkpoint(
        conn,
        tenant_id,
        warehouse_id,
        assortment_id,
        recalc_from,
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
            SELECT stock_qty, total_cost_minor, recalc_from
            FROM stock_balances
            WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
            FOR UPDATE
            """,
            (tenant_id, warehouse_id, assortment_id),
        )
        bal_row = await cur.fetchone()
        if bal_row is not None and bal_row["recalc_from"] is not None:
            # Never snapshot dirty/unreplayed balances as a clean checkpoint.
            return
        balance_qty = Decimal(bal_row["stock_qty"]) if bal_row else Decimal("0")
        balance_cost = MinorMoney(int(bal_row["total_cost_minor"])) if bal_row else MinorMoney(0)

        await cur.execute(
            """
            SELECT moment, seq_id
            FROM stock_ledger
            WHERE tenant_id = %s
              AND warehouse_id = %s
              AND assortment_id = %s
              AND is_active = TRUE
            ORDER BY moment DESC, seq_id DESC
            LIMIT 1
            """,
            (tenant_id, warehouse_id, assortment_id),
        )
        last_move = await cur.fetchone()
        cutoff_moment = last_move["moment"] if last_move else _EPOCH_DT
        cutoff_seq_id = int(last_move["seq_id"]) if last_move else 0

        await cur.execute(
            """
            SELECT
                source_ledger_seq, receipt_moment, initial_qty, remaining_qty,
                unit_cost_minor, lot_id, expiry_date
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
            "receipt_ts_micros": _dt_to_micros(r["receipt_moment"]),
            "initial_qty_scaled": qty_to_scaled_int(Decimal(r["initial_qty"])),
            "remaining_qty_scaled": qty_to_scaled_int(Decimal(r["remaining_qty"])),
            "unit_cost_minor": int(r["unit_cost_minor"]),
            "lot_id": str(r["lot_id"]) if r["lot_id"] is not None else None,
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
        cutoff_moment=cutoff_moment,
        cutoff_seq_id=cutoff_seq_id,
        is_dirty=False,
    )
