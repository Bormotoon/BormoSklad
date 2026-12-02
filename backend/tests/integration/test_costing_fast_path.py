"""Integration tests for Fast-Path FIFO, FEFO, AVCO, STRICT_BLOCK, PERMISSIVE, and outbox."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import InsufficientStockError
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, WarehouseCreate
from bormosklad.modules.catalog.service import create_assortment, create_warehouse
from bormosklad.modules.costing.schemas import CostBalanceSnapshot, PostingMoveInput
from bormosklad.modules.costing.service import post_costing_moves
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.inventory.repository import (
    append_ledger_entries,
    lock_stock_balances,
    update_stock_balances_batch,
)
from bormosklad.modules.inventory.schemas import LedgerEntryCreate, StockBalanceUpdate

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


async def _cleanup_tenant(
    admin_pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> None:
    async with admin_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "DELETE FROM procrastinate_jobs WHERE args->>'tenant_id' = %s",
            (str(tenant_id),),
        )
        await conn.execute(
            "DELETE FROM monthly_cost_checkpoints WHERE tenant_id = %s", (tenant_id,)
        )
        await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))


@pytest.mark.integration
async def test_fast_path_fifo_and_strict_block(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-fifo-{uuid7().hex[:8]}", name="FIFO Tenant"),
    )
    try:
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="Main"))
        sku = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Widget"))
        t0 = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
        t1 = t0 + timedelta(hours=1)
        t2 = t0 + timedelta(hours=2)

        async with tenant_tx(app_pool, tenant.id) as conn:
            # Two receipts: 2 @ 100.00 RUB, then 3 @ 200.00 RUB
            for moment, qty, unit_cost in [
                (t0, Qty(Decimal("2.000000")), MinorMoney(100_0000)),
                (t1, Qty(Decimal("3.000000")), MinorMoney(200_0000)),
            ]:
                bals = await lock_stock_balances(conn, tenant.id, [(wh.id, sku.id)])
                line_id = uuid7()
                entries = await append_ledger_entries(
                    conn,
                    [
                        LedgerEntryCreate(
                            tenant_id=tenant.id,
                            warehouse_id=wh.id,
                            assortment_id=sku.id,
                            document_id=uuid7(),
                            doc_line_id=line_id,
                            doc_revision=1,
                            doc_type="supply",
                            moment=moment,
                            direction=1,
                            qty_delta=qty,
                            inward_unit_cost_minor=unit_cost,
                        )
                    ],
                )
                snaps = {
                    k: CostBalanceSnapshot(
                        warehouse_id=v.warehouse_id,
                        assortment_id=v.assortment_id,
                        stock_qty=v.stock_qty,
                        total_cost_minor=v.total_cost_minor,
                        last_moment=v.last_moment,
                        recalc_from=v.recalc_from,
                    )
                    for k, v in bals.items()
                }
                out = await post_costing_moves(
                    conn,
                    tenant_id=tenant.id,
                    moment=moment,
                    costing_method="FIFO",
                    stock_policy="STRICT_BLOCK",
                    moves=[
                        PostingMoveInput(
                            warehouse_id=wh.id,
                            assortment_id=sku.id,
                            doc_line_id=line_id,
                            direction=1,
                            qty=qty,
                            inward_unit_cost_minor=unit_cost,
                        )
                    ],
                    balances=snaps,
                    ledger_seq_by_line={line_id: entries[0].seq_id},
                )
                await update_stock_balances_batch(
                    conn,
                    tenant.id,
                    [
                        StockBalanceUpdate(
                            warehouse_id=b.warehouse_id,
                            assortment_id=b.assortment_id,
                            stock_qty=b.stock_qty,
                            total_cost_minor=b.total_cost_minor,
                            last_moment=b.last_moment,
                            recalc_from=b.recalc_from,
                        )
                        for b in out.updated_balances
                    ],
                )

            # Issue 4 units: 2*100 + 2*200 = 600.00 RUB (600_0000 minor)
            bals = await lock_stock_balances(conn, tenant.id, [(wh.id, sku.id)])
            sell_line = uuid7()
            sell_entries = await append_ledger_entries(
                conn,
                [
                    LedgerEntryCreate(
                        tenant_id=tenant.id,
                        warehouse_id=wh.id,
                        assortment_id=sku.id,
                        document_id=uuid7(),
                        doc_line_id=sell_line,
                        doc_revision=1,
                        doc_type="demand",
                        moment=t2,
                        direction=-1,
                        qty_delta=Qty(Decimal("4.000000")),
                    )
                ],
            )
            snaps = {
                k: CostBalanceSnapshot(
                    warehouse_id=v.warehouse_id,
                    assortment_id=v.assortment_id,
                    stock_qty=v.stock_qty,
                    total_cost_minor=v.total_cost_minor,
                    last_moment=v.last_moment,
                    recalc_from=v.recalc_from,
                )
                for k, v in bals.items()
            }
            out = await post_costing_moves(
                conn,
                tenant_id=tenant.id,
                moment=t2,
                costing_method="FIFO",
                stock_policy="STRICT_BLOCK",
                moves=[
                    PostingMoveInput(
                        warehouse_id=wh.id,
                        assortment_id=sku.id,
                        doc_line_id=sell_line,
                        direction=-1,
                        qty=Qty(Decimal("4.000000")),
                    )
                ],
                balances=snaps,
                ledger_seq_by_line={sell_line: sell_entries[0].seq_id},
            )
            assert out.line_results[0].computed_cost_minor == 600_0000
            assert out.line_results[0].has_negative_cost is False
            assert out.updated_balances[0].stock_qty == Decimal("1.000000")
            assert out.updated_balances[0].total_cost_minor == 200_0000

            # STRICT_BLOCK raises InsufficientStockError when requesting 2 > 1
            with pytest.raises(InsufficientStockError):
                await post_costing_moves(
                    conn,
                    tenant_id=tenant.id,
                    moment=t2 + timedelta(minutes=1),
                    costing_method="FIFO",
                    stock_policy="STRICT_BLOCK",
                    moves=[
                        PostingMoveInput(
                            warehouse_id=wh.id,
                            assortment_id=sku.id,
                            doc_line_id=uuid7(),
                            direction=-1,
                            qty=Qty(Decimal("2.000000")),
                        )
                    ],
                    balances={
                        (wh.id, sku.id): out.updated_balances[0],
                    },
                    ledger_seq_by_line={},
                )
    finally:
        await _cleanup_tenant(admin_pool, tenant.id)


@pytest.mark.integration
async def test_fast_path_fefo_permissive_and_backdated_outbox(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-fefo-{uuid7().hex[:8]}", name="FEFO Tenant"),
    )
    try:
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="Main"))
        sku = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="LotItem", tracking_type="LOT")
        )
        lot_late = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(
                kind="consignment",
                parent_id=sku.id,
                name="Lot Late",
                expiry_date=date(2026, 12, 31),
            ),
        )
        lot_early = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(
                kind="consignment",
                parent_id=sku.id,
                name="Lot Early",
                expiry_date=date(2026, 6, 1),
            ),
        )
        t0 = datetime(2026, 2, 1, 10, 0, tzinfo=UTC)
        t1 = t0 + timedelta(hours=1)
        t2 = t0 + timedelta(hours=2)

        async with tenant_tx(app_pool, tenant.id) as conn:
            # Receive lot_late first (1 @ 50), then lot_early (1 @ 90)
            for moment, lot, unit_cost in [
                (t0, lot_late, MinorMoney(50_0000)),
                (t1, lot_early, MinorMoney(90_0000)),
            ]:
                bals = await lock_stock_balances(conn, tenant.id, [(wh.id, sku.id)])
                line_id = uuid7()
                entries = await append_ledger_entries(
                    conn,
                    [
                        LedgerEntryCreate(
                            tenant_id=tenant.id,
                            warehouse_id=wh.id,
                            assortment_id=sku.id,
                            lot_id=lot.id,
                            document_id=uuid7(),
                            doc_line_id=line_id,
                            doc_revision=1,
                            doc_type="supply",
                            moment=moment,
                            direction=1,
                            qty_delta=Qty(Decimal("1.000000")),
                            inward_unit_cost_minor=unit_cost,
                        )
                    ],
                )
                snaps = {
                    k: CostBalanceSnapshot(
                        warehouse_id=v.warehouse_id,
                        assortment_id=v.assortment_id,
                        stock_qty=v.stock_qty,
                        total_cost_minor=v.total_cost_minor,
                        last_moment=v.last_moment,
                        recalc_from=v.recalc_from,
                    )
                    for k, v in bals.items()
                }
                out = await post_costing_moves(
                    conn,
                    tenant_id=tenant.id,
                    moment=moment,
                    costing_method="FIFO",
                    stock_policy="PERMISSIVE",
                    moves=[
                        PostingMoveInput(
                            warehouse_id=wh.id,
                            assortment_id=sku.id,
                            lot_id=lot.id,
                            expiry_date=lot.expiry_date,
                            doc_line_id=line_id,
                            direction=1,
                            qty=Qty(Decimal("1.000000")),
                            inward_unit_cost_minor=unit_cost,
                            tracking_type="LOT",
                        )
                    ],
                    balances=snaps,
                    ledger_seq_by_line={line_id: entries[0].seq_id},
                )
                await update_stock_balances_batch(
                    conn,
                    tenant.id,
                    [
                        StockBalanceUpdate(
                            warehouse_id=b.warehouse_id,
                            assortment_id=b.assortment_id,
                            stock_qty=b.stock_qty,
                            total_cost_minor=b.total_cost_minor,
                            last_moment=b.last_moment,
                            recalc_from=b.recalc_from,
                        )
                        for b in out.updated_balances
                    ],
                )

            # Issue 3 units under FEFO + PERMISSIVE:
            # Consumes lot_early (90) then lot_late (50), 1 unit uncovered -> cost=140, neg=True
            bals = await lock_stock_balances(conn, tenant.id, [(wh.id, sku.id)])
            sell_line = uuid7()
            sell_entries = await append_ledger_entries(
                conn,
                [
                    LedgerEntryCreate(
                        tenant_id=tenant.id,
                        warehouse_id=wh.id,
                        assortment_id=sku.id,
                        document_id=uuid7(),
                        doc_line_id=sell_line,
                        doc_revision=1,
                        doc_type="demand",
                        moment=t2,
                        direction=-1,
                        qty_delta=Qty(Decimal("3.000000")),
                    )
                ],
            )
            snaps = {
                k: CostBalanceSnapshot(
                    warehouse_id=v.warehouse_id,
                    assortment_id=v.assortment_id,
                    stock_qty=v.stock_qty,
                    total_cost_minor=v.total_cost_minor,
                    last_moment=v.last_moment,
                    recalc_from=v.recalc_from,
                )
                for k, v in bals.items()
            }
            out = await post_costing_moves(
                conn,
                tenant_id=tenant.id,
                moment=t2,
                costing_method="FIFO",
                stock_policy="PERMISSIVE",
                moves=[
                    PostingMoveInput(
                        warehouse_id=wh.id,
                        assortment_id=sku.id,
                        doc_line_id=sell_line,
                        direction=-1,
                        qty=Qty(Decimal("3.000000")),
                        tracking_type="LOT",
                    )
                ],
                balances=snaps,
                ledger_seq_by_line={sell_line: sell_entries[0].seq_id},
            )
            assert out.line_results[0].computed_cost_minor == 140_0000
            assert out.line_results[0].has_negative_cost is True
            assert out.updated_balances[0].stock_qty == Decimal("-1.000000")

            # Now backdated receipt at t0 - 1h -> enqueues costing.repost_sku
            backdated_out = await post_costing_moves(
                conn,
                tenant_id=tenant.id,
                moment=t0 - timedelta(hours=1),
                costing_method="FIFO",
                stock_policy="PERMISSIVE",
                moves=[
                    PostingMoveInput(
                        warehouse_id=wh.id,
                        assortment_id=sku.id,
                        doc_line_id=uuid7(),
                        direction=1,
                        qty=Qty(Decimal("1.000000")),
                        inward_unit_cost_minor=MinorMoney(30_0000),
                    )
                ],
                balances={(wh.id, sku.id): out.updated_balances[0]},
                ledger_seq_by_line={},
            )
            assert backdated_out.line_results[0].is_backdated is True
            assert backdated_out.repost_enqueued_keys == [(wh.id, sku.id)]
    finally:
        await _cleanup_tenant(admin_pool, tenant.id)
