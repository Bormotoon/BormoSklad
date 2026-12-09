"""Integration test for P0-06: negative sale -> backdated supply -> repost_sku replay."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, WarehouseCreate
from bormosklad.modules.catalog.service import create_assortment, create_warehouse
from bormosklad.modules.costing.checkpoints import generate_monthly_checkpoint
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
from bormosklad.workers.tasks import repost_sku

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_backdated_supply_recalculates_negative_sale_via_rust_replay(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-replay-{uuid7().hex[:8]}", name="Replay Tenant"),
    )
    try:
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="Main"))
        sku = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="ReplaySKU"))
        org_id = uuid7()
        t0 = datetime(2026, 3, 10, 10, 0, tzinfo=UTC)
        t1 = t0 + timedelta(days=2)

        demand_doc_id = uuid7()
        demand_line_id = uuid7()
        supply_doc_id = uuid7()
        supply_line_id = uuid7()

        async with tenant_tx(app_pool, tenant.id) as conn:
            # Create an initial clean checkpoint on 2026-03-01 with 0 stock
            await generate_monthly_checkpoint(
                conn,
                tenant_id=tenant.id,
                warehouse_id=wh.id,
                assortment_id=sku.id,
                checkpoint_month=datetime(2026, 3, 1, tzinfo=UTC).date(),
            )

            # Seed organization to satisfy documents.organization_id FK
            await conn.execute(
                "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
                (org_id, tenant.id, "Replay Org"),
            )
            # Insert demand doc + line (selling 2 units into negative at t1)
            await conn.execute(
                """
                INSERT INTO documents (id, tenant_id, doc_type, doc_number, moment, organization_id)
                VALUES (%s, %s, 'demand', 'D-001', %s, %s)
                """,
                (demand_doc_id, tenant.id, t1, org_id),
            )
            await conn.execute(
                """
                INSERT INTO document_lines (
                    id, tenant_id, document_id, line_no, assortment_id, quantity, price_minor
                ) VALUES (%s, %s, %s, 1, %s, %s, %s)
                """,
                (demand_line_id, tenant.id, demand_doc_id, sku.id, Decimal("2"), 500_0000),
            )

            bals = await lock_stock_balances(conn, tenant.id, [(wh.id, sku.id)])
            sell_entries = await append_ledger_entries(
                conn,
                [
                    LedgerEntryCreate(
                        tenant_id=tenant.id,
                        warehouse_id=wh.id,
                        assortment_id=sku.id,
                        document_id=demand_doc_id,
                        doc_line_id=demand_line_id,
                        doc_revision=1,
                        doc_type="demand",
                        moment=t1,
                        direction=-1,
                        qty_delta=Qty(Decimal("2.000000")),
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
            out_sell = await post_costing_moves(
                conn,
                tenant_id=tenant.id,
                moment=t1,
                costing_method="FIFO",
                stock_policy="PERMISSIVE",
                moves=[
                    PostingMoveInput(
                        warehouse_id=wh.id,
                        assortment_id=sku.id,
                        doc_line_id=demand_line_id,
                        direction=-1,
                        qty=Qty(Decimal("2.000000")),
                    )
                ],
                balances=snaps,
                ledger_seq_by_line={demand_line_id: sell_entries[0].seq_id},
            )
            assert out_sell.line_results[0].has_negative_cost is True
            assert out_sell.line_results[0].computed_cost_minor == 0

            await conn.execute(
                """
                UPDATE document_lines
                SET computed_cost_minor = %s, has_negative_cost = %s
                WHERE id = %s
                """,
                (
                    out_sell.line_results[0].computed_cost_minor,
                    out_sell.line_results[0].has_negative_cost,
                    demand_line_id,
                ),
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
                    for b in out_sell.updated_balances
                ],
            )

            # Now post a backdated supply of 5 @ 120 RUB at t0 < t1
            await conn.execute(
                """
                INSERT INTO documents (id, tenant_id, doc_type, doc_number, moment, organization_id)
                VALUES (%s, %s, 'supply', 'S-001', %s, %s)
                """,
                (supply_doc_id, tenant.id, t0, org_id),
            )
            await conn.execute(
                """
                INSERT INTO document_lines (
                    id, tenant_id, document_id, line_no, assortment_id, quantity, price_minor
                ) VALUES (%s, %s, %s, 1, %s, %s, %s)
                """,
                (supply_line_id, tenant.id, supply_doc_id, sku.id, Decimal("5"), 120_0000),
            )

            bals2 = await lock_stock_balances(conn, tenant.id, [(wh.id, sku.id)])
            sup_entries = await append_ledger_entries(
                conn,
                [
                    LedgerEntryCreate(
                        tenant_id=tenant.id,
                        warehouse_id=wh.id,
                        assortment_id=sku.id,
                        document_id=supply_doc_id,
                        doc_line_id=supply_line_id,
                        doc_revision=1,
                        doc_type="supply",
                        moment=t0,
                        direction=1,
                        qty_delta=Qty(Decimal("5.000000")),
                        inward_unit_cost_minor=MinorMoney(120_0000),
                    )
                ],
            )
            snaps2 = {
                k: CostBalanceSnapshot(
                    warehouse_id=v.warehouse_id,
                    assortment_id=v.assortment_id,
                    stock_qty=v.stock_qty,
                    total_cost_minor=v.total_cost_minor,
                    last_moment=v.last_moment,
                    recalc_from=v.recalc_from,
                )
                for k, v in bals2.items()
            }
            out_sup = await post_costing_moves(
                conn,
                tenant_id=tenant.id,
                moment=t0,
                costing_method="FIFO",
                stock_policy="PERMISSIVE",
                moves=[
                    PostingMoveInput(
                        warehouse_id=wh.id,
                        assortment_id=sku.id,
                        doc_line_id=supply_line_id,
                        direction=1,
                        qty=Qty(Decimal("5.000000")),
                        inward_unit_cost_minor=MinorMoney(120_0000),
                    )
                ],
                balances=snaps2,
                ledger_seq_by_line={supply_line_id: sup_entries[0].seq_id},
            )
            assert out_sup.line_results[0].is_backdated is True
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
                    for b in out_sup.updated_balances
                ],
            )

        # Execute the Procrastinate task function directly
        replayed = await repost_sku(str(tenant.id), str(wh.id), str(sku.id))
        assert replayed == 2

        async with tenant_tx(app_pool, tenant.id) as conn:
            cur = await conn.execute(
                "SELECT computed_cost_minor, has_negative_cost FROM document_lines WHERE id = %s",
                (demand_line_id,),
            )
            row = await cur.fetchone()
            assert row is not None
            assert row[0] == 240_0000  # 2 * 120 RUB
            assert row[1] is False

            cur2 = await conn.execute(
                """
                SELECT stock_qty, total_cost_minor, recalc_from
                FROM stock_balances
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                """,
                (tenant.id, wh.id, sku.id),
            )
            bal_row = await cur2.fetchone()
            assert bal_row is not None
            assert bal_row[0] == Decimal("3.000000")
            assert bal_row[1] == 360_0000  # 3 * 120 RUB
            assert bal_row[2] is None
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM procrastinate_jobs WHERE args->>'tenant_id' = %s",
                (str(tenant.id),),
            )
            await conn.execute(
                "DELETE FROM monthly_cost_checkpoints WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
