"""Fast-Path FIFO/AVCO/FEFO costing service and backdated replay scheduler."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from psycopg.rows import dict_row

from bormosklad.core.errors import InsufficientStockError
from bormosklad.core.money import QTY_SCALE, MinorMoney, qty_to_scaled_int
from bormosklad.core.outbox import enqueue_task
from bormosklad.modules.costing import repository
from bormosklad.modules.costing.schemas import (
    CostBalanceSnapshot,
    CostingMethod,
    CostingPostingOutput,
    PostingLineCostResult,
    PostingMoveInput,
    StockPolicy,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from uuid import UUID

    from psycopg import AsyncConnection


def calc_line_cost_minor(qty: Decimal, unit_cost_minor: MinorMoney) -> MinorMoney:
    """Compute total cost in MinorMoney from `NUMERIC(18,6)` qty and unit_cost_minor.

    Uses exact 10^6 integer scaling matching Rust `bormosklad_core` replay; zero floats.
    """
    qty_scaled = qty_to_scaled_int(qty)
    total = (qty_scaled * unit_cost_minor) // QTY_SCALE
    return MinorMoney(total)


async def post_costing_moves(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    moment: datetime,
    costing_method: CostingMethod,
    stock_policy: StockPolicy,
    moves: Sequence[PostingMoveInput],
    balances: dict[tuple[UUID, UUID], CostBalanceSnapshot],
    ledger_seq_by_line: dict[UUID, int],
) -> CostingPostingOutput:
    """Evaluate Fast-Path FIFO/AVCO/FEFO or schedule backdated `costing.repost_sku`.

    Caller MUST already hold `FOR UPDATE` locks on `stock_balances` for all `(wh, sku)` keys
    and have inserted the active `stock_ledger` rows (providing `ledger_seq_by_line`).
    """
    working_balances: dict[tuple[UUID, UUID], CostBalanceSnapshot] = {
        key: bal.model_copy() for key, bal in balances.items()
    }
    results: list[PostingLineCostResult] = []
    repost_keys: set[tuple[UUID, UUID]] = set()

    for move in moves:
        key = (move.warehouse_id, move.assortment_id)
        bal = working_balances[key]
        is_backdated = (bal.recalc_from is not None) or (
            bal.last_moment is not None and moment < bal.last_moment
        )

        if is_backdated:
            if stock_policy == "STRICT_BLOCK" and move.direction == -1:
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        """
                        SELECT COALESCE(MIN(running_qty), 0) AS min_running_qty
                        FROM (
                            SELECT
                                moment,
                                SUM(CASE WHEN direction = 1 THEN qty_delta ELSE -qty_delta END)
                                    OVER (ORDER BY moment ASC, seq_id ASC) AS running_qty
                            FROM stock_ledger
                            WHERE tenant_id = %s
                              AND warehouse_id = %s
                              AND assortment_id = %s
                              AND is_active = TRUE
                        ) s
                        WHERE moment >= %s
                        """,
                        (tenant_id, move.warehouse_id, move.assortment_id, moment),
                    )
                    min_row = await cur.fetchone()
                min_running = Decimal(min_row["min_running_qty"]) if min_row else Decimal("0")
                if min_running < 0:
                    raise InsufficientStockError(
                        f"Insufficient stock for backdated move on assortment "
                        f"{move.assortment_id} in warehouse {move.warehouse_id}: "
                        f"min_running_qty={min_running}, requested={move.qty}"
                    )
            # Backdated posting: update quantity delta and enqueue deduplicated async replay.
            delta = move.qty if move.direction == 1 else -move.qty
            bal.stock_qty = bal.stock_qty + delta
            if bal.recalc_from is None or moment < bal.recalc_from:
                bal.recalc_from = moment

            if key not in repost_keys:
                repost_keys.add(key)
                await repository.mark_checkpoints_dirty_from(
                    conn,
                    tenant_id,
                    move.warehouse_id,
                    move.assortment_id,
                    moment,
                )
                lock_key = f"repost:{tenant_id}:{move.warehouse_id}:{move.assortment_id}"
                await enqueue_task(
                    conn,
                    queue_name="costing",
                    task_name="costing.repost_sku",
                    args={
                        "tenant_id": str(tenant_id),
                        "warehouse_id": str(move.warehouse_id),
                        "assortment_id": str(move.assortment_id),
                    },
                    lock=lock_key,
                    queueing_lock=lock_key,
                )

            results.append(
                PostingLineCostResult(
                    doc_line_id=move.doc_line_id,
                    computed_cost_minor=MinorMoney(0),
                    has_negative_cost=False,
                    is_backdated=True,
                )
            )
            continue

        # Fast-Path (moment >= last_moment)
        if move.direction == 1:
            if move.inward_unit_cost_minor is not None:
                unit_cost = move.inward_unit_cost_minor
            elif move.is_sales_return:
                unit_cost = await _get_last_outward_unit_cost(
                    conn,
                    tenant_id=tenant_id,
                    warehouse_id=move.warehouse_id,
                    assortment_id=move.assortment_id,
                    at_or_before=moment,
                )
            else:
                unit_cost = MinorMoney(0)
            effective_qty = (
                max(Decimal("0"), bal.stock_qty + move.qty) if bal.stock_qty < 0 else move.qty
            )
            if move.inward_total_cost_minor is not None and effective_qty == move.qty:
                total_cost = move.inward_total_cost_minor
            else:
                total_cost = calc_line_cost_minor(effective_qty, unit_cost)

            if costing_method == "FIFO" and effective_qty > 0:
                seq = ledger_seq_by_line[move.doc_line_id]
                base_cost = calc_line_cost_minor(effective_qty, unit_cost)
                rem = int(total_cost) - int(base_cost)
                if rem != 0 and effective_qty > Decimal("1"):
                    main_qty = effective_qty - Decimal("1")
                    await repository.insert_cost_layer(
                        conn,
                        tenant_id=tenant_id,
                        warehouse_id=move.warehouse_id,
                        assortment_id=move.assortment_id,
                        lot_id=move.lot_id,
                        expiry_date=move.expiry_date,
                        source_ledger_seq=seq,
                        receipt_moment=moment,
                        initial_qty=main_qty,
                        remaining_qty=main_qty,
                        unit_cost_minor=unit_cost,
                    )
                    await repository.insert_cost_layer(
                        conn,
                        tenant_id=tenant_id,
                        warehouse_id=move.warehouse_id,
                        assortment_id=move.assortment_id,
                        lot_id=move.lot_id,
                        expiry_date=move.expiry_date,
                        source_ledger_seq=seq,
                        receipt_moment=moment,
                        initial_qty=Decimal("1"),
                        remaining_qty=Decimal("1"),
                        unit_cost_minor=MinorMoney(unit_cost + rem),
                    )
                else:
                    await repository.insert_cost_layer(
                        conn,
                        tenant_id=tenant_id,
                        warehouse_id=move.warehouse_id,
                        assortment_id=move.assortment_id,
                        lot_id=move.lot_id,
                        expiry_date=move.expiry_date,
                        source_ledger_seq=seq,
                        receipt_moment=moment,
                        initial_qty=effective_qty,
                        remaining_qty=effective_qty,
                        unit_cost_minor=unit_cost,
                    )

            bal.stock_qty = bal.stock_qty + move.qty
            bal.total_cost_minor = MinorMoney(bal.total_cost_minor + total_cost)
            bal.last_moment = moment

            results.append(
                PostingLineCostResult(
                    doc_line_id=move.doc_line_id,
                    computed_cost_minor=total_cost,
                    has_negative_cost=False,
                    is_backdated=False,
                )
            )
            continue

        # Outward move (direction == -1)
        if stock_policy == "STRICT_BLOCK" and bal.stock_qty < move.qty:
            raise InsufficientStockError(
                f"Insufficient stock for assortment {move.assortment_id} "
                f"in warehouse {move.warehouse_id}: available={bal.stock_qty}, requested={move.qty}"
            )

        if costing_method == "AVCO":
            computed_cost, has_negative = consume_avco(bal, move.qty)
            bal.stock_qty = bal.stock_qty - move.qty
            bal.total_cost_minor = MinorMoney(max(0, bal.total_cost_minor - computed_cost))
            bal.last_moment = moment
            results.append(
                PostingLineCostResult(
                    doc_line_id=move.doc_line_id,
                    computed_cost_minor=computed_cost,
                    has_negative_cost=has_negative,
                    is_backdated=False,
                )
            )
            continue

        # FIFO or FEFO (when tracking_type == 'LOT')
        use_fefo = move.tracking_type == "LOT"
        layers = await repository.fetch_open_layers_for_update(
            conn,
            tenant_id,
            move.warehouse_id,
            move.assortment_id,
            fefo=use_fefo,
        )
        to_consume = move.qty
        total_consumed_cost = 0
        remaining_layers_cost = 0
        layer_updates: list[tuple[UUID, Decimal]] = []
        for layer in layers:
            if to_consume <= 0:
                remaining_layers_cost += calc_line_cost_minor(
                    layer.remaining_qty, layer.unit_cost_minor
                )
                continue
            take = min(to_consume, layer.remaining_qty)
            new_remaining = layer.remaining_qty - take
            layer_cost = calc_line_cost_minor(
                layer.remaining_qty, layer.unit_cost_minor
            ) - calc_line_cost_minor(new_remaining, layer.unit_cost_minor)

            total_consumed_cost += layer_cost
            layer_updates.append((layer.id, new_remaining))
            if new_remaining > 0:
                remaining_layers_cost += calc_line_cost_minor(new_remaining, layer.unit_cost_minor)
            to_consume = to_consume - take
        if layer_updates:
            await repository.update_layer_remaining_qtys_batch(conn, tenant_id, layer_updates)

        has_negative = to_consume > 0
        computed_cost = MinorMoney(total_consumed_cost)
        bal.stock_qty = bal.stock_qty - move.qty
        bal.total_cost_minor = MinorMoney(max(0, bal.total_cost_minor - total_consumed_cost))
        bal.last_moment = moment

        results.append(
            PostingLineCostResult(
                doc_line_id=move.doc_line_id,
                computed_cost_minor=computed_cost,
                has_negative_cost=has_negative,
                is_backdated=False,
            )
        )

    return CostingPostingOutput(
        line_results=results,
        updated_balances=list(working_balances.values()),
        repost_enqueued_keys=sorted(repost_keys),
    )


def consume_avco(bal: CostBalanceSnapshot, qty: Decimal) -> tuple[MinorMoney, bool]:
    """Compute AVCO outward cost in pure integer arithmetic."""
    if bal.stock_qty <= 0:
        return MinorMoney(0), True

    covered_qty = min(qty, bal.stock_qty)
    has_negative = qty > bal.stock_qty
    covered_scaled = qty_to_scaled_int(covered_qty)
    stock_scaled = qty_to_scaled_int(bal.stock_qty)
    if stock_scaled <= 0:
        return MinorMoney(0), True

    cost = (bal.total_cost_minor * covered_scaled + (stock_scaled // 2)) // stock_scaled
    return MinorMoney(cost), has_negative


async def _get_last_outward_unit_cost(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    at_or_before: datetime,
) -> MinorMoney:
    """Resolve the latest outward unit cost for sales return restoration."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT qty_delta, computed_cost_minor
            FROM stock_ledger
            WHERE tenant_id = %s
              AND warehouse_id = %s
              AND assortment_id = %s
              AND is_active = TRUE
              AND direction = -1
              AND moment <= %s
              AND qty_delta > 0
            ORDER BY moment DESC, seq_id DESC
            LIMIT 1
            """,
            (tenant_id, warehouse_id, assortment_id, at_or_before),
        )
        row = await cur.fetchone()
    if row is None:
        return MinorMoney(0)
    qty_scaled = qty_to_scaled_int(Decimal(row["qty_delta"]))
    if qty_scaled <= 0:
        return MinorMoney(0)
    cost_minor = int(row["computed_cost_minor"])
    return MinorMoney((cost_minor * QTY_SCALE + (qty_scaled // 2)) // qty_scaled)
