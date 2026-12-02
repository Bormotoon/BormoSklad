"""Concurrent integration test verifying deadlock-free deterministic stock locking."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.db import create_db_pool, tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, WarehouseCreate
from bormosklad.modules.catalog.service import create_assortment, create_warehouse
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.inventory.repository import (
    append_ledger_entries,
    lock_stock_balances,
    update_stock_balances_batch,
)
from bormosklad.modules.inventory.schemas import LedgerEntryCreate, StockBalanceUpdate
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_inventory_deadlock_free_20_concurrent_postings(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """20 parallel coroutines posting overlapping SKUs in opposite order produce 0 deadlocks."""
    pool = create_db_pool(APP_DATABASE_URL, min_size=4, max_size=24)
    async with pool:
        tenant = await create_tenant(
            pool,
            TenantCreate(slug=f"test-deadlock-{uuid7().hex[:8]}", name="Deadlock Test"),
        )
        try:
            wh1 = await create_warehouse(pool, tenant.id, WarehouseCreate(name="WH-1"))
            wh2 = await create_warehouse(pool, tenant.id, WarehouseCreate(name="WH-2"))
            sku_a = await create_assortment(
                pool, tenant.id, AssortmentCreate(kind="product", name="SKU-A")
            )
            sku_b = await create_assortment(
                pool, tenant.id, AssortmentCreate(kind="product", name="SKU-B")
            )

            base_keys = [(wh1.id, sku_a.id), (wh2.id, sku_b.id), (wh1.id, sku_b.id)]

            async def worker(idx: int) -> None:
                # Reverse key order on odd workers to deliberately provoke AB-BA deadlocks
                # if lock_stock_balances did not sort lexicographically.
                keys = list(reversed(base_keys)) if idx % 2 == 1 else list(base_keys)
                doc_id = uuid7()
                now = datetime.now(UTC)
                qty = Qty(Decimal("2.500000"))

                async with tenant_tx(pool, tenant.id) as conn:
                    balances = await lock_stock_balances(conn, tenant.id, keys)
                    entries = [
                        LedgerEntryCreate(
                            tenant_id=tenant.id,
                            warehouse_id=wh_id,
                            assortment_id=item_id,
                            document_id=doc_id,
                            doc_line_id=uuid7(),
                            doc_revision=1,
                            doc_type="supply",
                            moment=now,
                            direction=1,
                            qty_delta=qty,
                            inward_unit_cost_minor=MinorMoney(100_0000),
                            computed_cost_minor=MinorMoney(250_0000),
                        )
                        for wh_id, item_id in keys
                    ]
                    await append_ledger_entries(conn, entries)
                    updates = [
                        StockBalanceUpdate(
                            warehouse_id=wh_id,
                            assortment_id=item_id,
                            stock_qty=balances[(wh_id, item_id)].stock_qty + qty,
                            total_cost_minor=MinorMoney(
                                balances[(wh_id, item_id)].total_cost_minor + 250_0000
                            ),
                            last_moment=now,
                            recalc_from=None,
                        )
                        for wh_id, item_id in sorted(set(keys))
                    ]
                    await update_stock_balances_batch(conn, tenant.id, updates)

            await asyncio.gather(*(worker(i) for i in range(20)))

            async with tenant_tx(pool, tenant.id) as conn:
                cur = await conn.execute(
                    """
                    SELECT
                        sb.warehouse_id,
                        sb.assortment_id,
                        sb.stock_qty,
                        COALESCE((
                            SELECT SUM(sl.qty_delta * sl.direction)
                            FROM stock_ledger sl
                            WHERE sl.tenant_id = sb.tenant_id
                              AND sl.warehouse_id = sb.warehouse_id
                              AND sl.assortment_id = sb.assortment_id
                              AND sl.is_active = TRUE
                        ), 0) AS ledger_sum
                    FROM stock_balances sb
                    WHERE sb.tenant_id = %s
                    """,
                    (tenant.id,),
                )
                rows = await cur.fetchall()
                assert len(rows) == 3
                for _wh_id, _item_id, stock_qty, ledger_sum in rows:
                    assert stock_qty == Decimal("50.000000")
                    assert stock_qty == ledger_sum
        finally:
            async with admin_pool.connection() as conn, conn.transaction():
                await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
