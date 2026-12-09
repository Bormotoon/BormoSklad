"""Slot-level TSD inventory count reconciliation (auto-generating enter/loss deltas)."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, Field

from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney
from bormosklad.modules.inventory.lots_slots import ZERO_UUID

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


class CountedItem(BaseModel):
    assortment_id: UUID
    slot_id: UUID | None = None
    counted_qty: Decimal = Field(ge=Decimal("0"))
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
        slot_balances: dict[tuple[UUID, UUID | None], Decimal] = {}
        for r in await slot_cur.fetchall():
            norm_slot = None if r[1] is None or r[1] == ZERO_UUID else r[1]
            key = (r[0], norm_slot)
            slot_balances[key] = slot_balances.get(key, Decimal("0")) + Decimal(r[2])

        wh_cur = await conn.execute(
            """
            SELECT assortment_id, COALESCE(stock_qty, 0) AS qty
            FROM stock_balances
            WHERE tenant_id = %s AND warehouse_id = %s
            """,
            (tenant_id, warehouse_id),
        )
        wh_balances: dict[UUID, Decimal] = {r[0]: Decimal(r[1]) for r in await wh_cur.fetchall()}

    # Aggregate duplicate (assortment_id, slot_id) entries in counted_items.
    aggregated: dict[tuple[UUID, UUID | None], tuple[Decimal, MinorMoney]] = {}
    for item in counted_items:
        norm_slot = None if item.slot_id is None or item.slot_id == ZERO_UUID else item.slot_id
        key = (item.assortment_id, norm_slot)
        prev_qty, prev_cost = aggregated.get(key, (Decimal("0"), item.unit_cost_minor))
        aggregated[key] = (
            prev_qty + item.counted_qty,
            item.unit_cost_minor if item.unit_cost_minor != 0 else prev_cost,
        )

    seen_slots: set[tuple[UUID, UUID | None]] = set()
    seen_assortments: set[UUID] = set()

    for (a_id, s_id), (counted_qty, unit_cost_minor) in aggregated.items():
        if s_id is not None:
            expected = slot_balances.get((a_id, s_id), Decimal("0"))
            seen_slots.add((a_id, s_id))
        else:
            slotted_sum = sum(
                (
                    qty
                    for (sa_id, ss_id), qty in slot_balances.items()
                    if sa_id == a_id and ss_id is not None
                ),
                Decimal("0"),
            )
            expected = wh_balances.get(a_id, Decimal("0")) - slotted_sum
            seen_slots.add((a_id, None))
            seen_assortments.add(a_id)
        delta = counted_qty - expected
        action = "enter" if delta > 0 else "loss" if delta < 0 else "match"
        out.append(
            InventoryDiscrepancy(
                assortment_id=a_id,
                slot_id=s_id,
                expected_qty=expected,
                counted_qty=counted_qty,
                delta_qty=abs(delta),
                action=action,
                unit_cost_minor=unit_cost_minor,
            )
        )

    if full_warehouse_count:
        has_slot_items = any(s_id is not None for _, s_id in aggregated)
        if has_slot_items:
            for (a_id, s_id), expected in slot_balances.items():
                if expected != 0 and (a_id, s_id) not in seen_slots:
                    out.append(
                        InventoryDiscrepancy(
                            assortment_id=a_id,
                            slot_id=s_id,
                            expected_qty=expected,
                            counted_qty=Decimal("0"),
                            delta_qty=abs(expected),
                            action="enter" if expected < 0 else "loss",
                            unit_cost_minor=MinorMoney(0),
                        )
                    )
            for a_id, wh_exp in wh_balances.items():
                if (a_id, None) in seen_slots:
                    continue
                slotted_sum = sum(
                    (
                        qty
                        for (sa_id, ss_id), qty in slot_balances.items()
                        if sa_id == a_id and ss_id is not None
                    ),
                    Decimal("0"),
                )
                unslotted_exp = wh_exp - slotted_sum
                if unslotted_exp != 0:
                    out.append(
                        InventoryDiscrepancy(
                            assortment_id=a_id,
                            slot_id=None,
                            expected_qty=unslotted_exp,
                            counted_qty=Decimal("0"),
                            delta_qty=abs(unslotted_exp),
                            action="enter" if unslotted_exp < 0 else "loss",
                            unit_cost_minor=MinorMoney(0),
                        )
                    )
        else:
            for a_id, expected in wh_balances.items():
                if expected != 0 and a_id not in seen_assortments:
                    out.append(
                        InventoryDiscrepancy(
                            assortment_id=a_id,
                            slot_id=None,
                            expected_qty=expected,
                            counted_qty=Decimal("0"),
                            delta_qty=abs(expected),
                            action="enter" if expected < 0 else "loss",
                            unit_cost_minor=MinorMoney(0),
                        )
                    )
    return out


CountedSlotItem = CountedItem
