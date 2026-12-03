"""Slot-level TSD inventory count reconciliation (auto-generating enter/loss deltas)."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel

from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


class CountedItem(BaseModel):
    assortment_id: UUID
    slot_id: UUID | None = None
    counted_qty: Decimal
    unit_cost_minor: MinorMoney = MinorMoney(0)


class InventoryDiscrepancy(BaseModel):
    assortment_id: UUID
    slot_id: UUID | None
    expected_qty: Decimal
    counted_qty: Decimal
    delta_qty: Decimal
    action: str  # 'enter' | 'loss' | 'match'
    unit_cost_minor: MinorMoney


async def compute_inventory_discrepancies(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    warehouse_id: UUID,
    counted_items: list[CountedSlotItem],
) -> list[InventoryDiscrepancy]:
    """Compare TSD-counted quantities against `stock_balances` / `stock_lot_slot_balances`."""
    out: list[InventoryDiscrepancy] = []
    async with tenant_tx(pool, tenant_id) as conn:
        for item in counted_items:
            if item.slot_id is not None:
                cur = await conn.execute(
                    """
                    SELECT COALESCE(SUM(stock_qty), 0)
                    FROM stock_lot_slot_balances
                    WHERE tenant_id = %s
                      AND warehouse_id = %s
                      AND assortment_id = %s
                      AND slot_id = %s
                    """,
                    (tenant_id, warehouse_id, item.assortment_id, item.slot_id),
                )
            else:
                cur = await conn.execute(
                    """
                    SELECT COALESCE(stock_qty, 0)
                    FROM stock_balances
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (tenant_id, warehouse_id, item.assortment_id),
                )
            row = await cur.fetchone()
            expected = Decimal(row[0]) if row is not None else Decimal("0")
            delta = item.counted_qty - expected
            action = "enter" if delta > 0 else "loss" if delta < 0 else "match"
            out.append(
                InventoryDiscrepancy(
                    assortment_id=item.assortment_id,
                    slot_id=item.slot_id,
                    expected_qty=expected,
                    counted_qty=item.counted_qty,
                    delta_qty=abs(delta),
                    action=action,
                    unit_cost_minor=item.unit_cost_minor,
                )
            )
    return out


CountedSlotItem = CountedItem
