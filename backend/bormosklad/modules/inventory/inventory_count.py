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
    *,
    full_warehouse_count: bool = False,
) -> list[InventoryDiscrepancy]:
    """Compare TSD-counted quantities against `stock_balances` / `stock_lot_slot_balances`."""
    out: list[InventoryDiscrepancy] = []
    async with tenant_tx(pool, tenant_id) as conn:
        slot_cur = await conn.execute(
            """
            SELECT assortment_id, slot_id, COALESCE(SUM(stock_qty), 0) AS qty
            FROM stock_lot_slot_balances
            WHERE tenant_id = %s AND warehouse_id = %s
            GROUP BY assortment_id, slot_id
            """,
            (tenant_id, warehouse_id),
        )
        slot_balances: dict[tuple[UUID, UUID | None], Decimal] = {
            (r[0], r[1]): Decimal(r[2]) for r in await slot_cur.fetchall()
        }

        wh_cur = await conn.execute(
            """
            SELECT assortment_id, COALESCE(stock_qty, 0) AS qty
            FROM stock_balances
            WHERE tenant_id = %s AND warehouse_id = %s
            """,
            (tenant_id, warehouse_id),
        )
        wh_balances: dict[UUID, Decimal] = {r[0]: Decimal(r[1]) for r in await wh_cur.fetchall()}

    seen_slots: set[tuple[UUID, UUID | None]] = set()
    seen_assortments: set[UUID] = set()

    for item in counted_items:
        if item.slot_id is not None:
            expected = slot_balances.get((item.assortment_id, item.slot_id), Decimal("0"))
            seen_slots.add((item.assortment_id, item.slot_id))
        else:
            expected = wh_balances.get(item.assortment_id, Decimal("0"))
            seen_assortments.add(item.assortment_id)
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

    if full_warehouse_count:
        has_slot_items = any(it.slot_id is not None for it in counted_items)
        if has_slot_items:
            for (a_id, s_id), expected in slot_balances.items():
                if expected > 0 and (a_id, s_id) not in seen_slots:
                    out.append(
                        InventoryDiscrepancy(
                            assortment_id=a_id,
                            slot_id=s_id,
                            expected_qty=expected,
                            counted_qty=Decimal("0"),
                            delta_qty=expected,
                            action="loss",
                            unit_cost_minor=MinorMoney(0),
                        )
                    )
        else:
            for a_id, expected in wh_balances.items():
                if expected > 0 and a_id not in seen_assortments:
                    out.append(
                        InventoryDiscrepancy(
                            assortment_id=a_id,
                            slot_id=None,
                            expected_qty=expected,
                            counted_qty=Decimal("0"),
                            delta_qty=expected,
                            action="loss",
                            unit_cost_minor=MinorMoney(0),
                        )
                    )
    return out


CountedSlotItem = CountedItem
