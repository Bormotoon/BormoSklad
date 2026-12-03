"""Integration tests for PHASE P1: report math, checkpoints/replay, and domain fixes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney, Qty, minor_to_decimal
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    BundleComponentInput,
    CounterpartyCreate,
    OrganizationCreate,
    WarehouseCreate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_counterparty,
    create_organization,
    create_warehouse,
    set_bundle_components,
)
from bormosklad.modules.costing.checkpoints import generate_monthly_checkpoint
from bormosklad.modules.costing.replay import replay_sku_from_checkpoint
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.finance.schemas import PaymentArticleCreate, PaymentCreate
from bormosklad.modules.finance.service import (
    create_payment,
    create_payment_article,
    get_pnl_report,
)
from bormosklad.modules.iam.rbac import EmployeeCreate, create_employee
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.integrations.mcp.server import execute_mcp_tool
from bormosklad.modules.inventory.inventory_count import (
    CountedSlotItem,
    compute_inventory_discrepancies,
)
from bormosklad.modules.reporting.olap import build_olap_profit_mart
from bormosklad.modules.reporting.service import get_profitability_report
from bormosklad.services.posting import create_document, delete_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_p1_01_reports_and_pnl_consistency(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    slug = f"p1rep-{uuid7().hex[-10:]}"
    tenant = await create_tenant(app_pool, TenantCreate(slug=slug, name="P1 Reports"))

    try:
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org P1"))
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH P1"))
        cp = await create_counterparty(app_pool, tenant.id, CounterpartyCreate(name="CP P1"))
        emp = await create_employee(
            app_pool, tenant.id, EmployeeCreate(name="Seller", login="seller")
        )
        sku1 = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Item 1"))
        sku2 = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Item 2"))
        sku3 = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Item 3"))

        sup_art = await create_payment_article(
            app_pool, tenant.id, PaymentArticleCreate(name="Supplier Pay", kind="EXPENSE")
        )
        rent_art = await create_payment_article(
            app_pool, tenant.id, PaymentArticleCreate(name="Office Rent", kind="EXPENSE")
        )

        t0 = datetime.now(UTC) - timedelta(days=5)
        t1 = t0 + timedelta(days=1)
        t2 = t0 + timedelta(days=2)

        sup = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-P1-1",
                moment=t0,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku1.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(100_0000),
                    ),
                    DocumentLineCreate(
                        assortment_id=sku2.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(200_0000),
                    ),
                    DocumentLineCreate(
                        assortment_id=sku3.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(300_0000),
                    ),
                ],
            ),
        )

        # Demand with 3 lines and 10% discount on every line:
        # 2*500*0.9 + 1*400*0.9 + 1*600*0.9 = 900 + 360 + 540 = 1800 RUB
        # COGS = 2*100 + 1*200 + 1*300 = 700 RUB
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-P1-1",
                moment=t1,
                applicable=True,
                organization_id=org.id,
                counterparty_id=cp.id,
                warehouse_id=wh.id,
                owner_id=emp.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku1.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(500_0000),
                        discount_bps=1000,
                    ),
                    DocumentLineCreate(
                        assortment_id=sku2.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(400_0000),
                        discount_bps=1000,
                    ),
                    DocumentLineCreate(
                        assortment_id=sku3.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(600_0000),
                        discount_bps=1000,
                    ),
                ],
            ),
        )

        # Sales return of 1 unit of sku1 (450 RUB revenue, 100 RUB COGS)
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="salesreturn",
                doc_number="RET-P1-1",
                moment=t2,
                applicable=True,
                organization_id=org.id,
                counterparty_id=cp.id,
                warehouse_id=wh.id,
                owner_id=emp.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku1.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(500_0000),
                        discount_bps=1000,
                    ),
                ],
            ),
        )

        # Payment linked to supply must NOT count as OPEX in P&L; rent DOES count.
        await create_payment(
            app_pool,
            tenant.id,
            PaymentCreate(
                doc_type="paymentout",
                doc_number="PO-SUP-1",
                moment=t1,
                organization_id=org.id,
                article_id=sup_art.id,
                linked_doc_id=sup.id,
                amount_minor=MinorMoney(6000_0000),
            ),
        )
        await create_payment(
            app_pool,
            tenant.id,
            PaymentCreate(
                doc_type="paymentout",
                doc_number="PO-RENT-1",
                moment=t1,
                organization_id=org.id,
                article_id=rent_art.id,
                amount_minor=MinorMoney(150_0000),
            ),
        )

        expected_rev = MinorMoney(1350_0000)  # 1800 - 450

        pnl = await get_pnl_report(app_pool, tenant.id, t0, t2 + timedelta(days=1))
        assert pnl.revenue_minor == expected_rev
        assert pnl.cogs_minor > 0
        assert pnl.expenses_minor == MinorMoney(150_0000)
        expected_cogs = pnl.cogs_minor

        for grp in ("product", "counterparty", "employee"):
            rows = await get_profitability_report(
                app_pool, tenant.id, t0, t2 + timedelta(days=1), group_by=grp
            )
            assert sum(r.revenue_minor for r in rows) == expected_rev
            assert sum(r.cogs_minor or 0 for r in rows) == expected_cogs

        olap = await build_olap_profit_mart(app_pool, tenant.id, t0, t2 + timedelta(days=1))
        assert sum(r["revenue_minor"] for r in olap) == expected_rev
        assert sum(r["cogs_minor"] for r in olap) == expected_cogs

        mcp_res = await execute_mcp_tool(
            app_pool,
            tenant_id=tenant.id,
            actor_id=None,
            can_view_cost=True,
            tool_name="get_profitability_summary",
            arguments={"days": 30},
        )
        assert Decimal(mcp_res["revenue"]) == minor_to_decimal(expected_rev)
        assert Decimal(mcp_res["cogs"]) == minor_to_decimal(expected_cogs)
        assert Decimal(mcp_res["profit"]) == minor_to_decimal(
            MinorMoney(expected_rev - expected_cogs)
        )
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            for tbl in (
                "finance_ledger",
                "payment_articles",
                "fifo_cost_layers",
                "stock_ledger",
                "stock_balances",
                "stock_sync_state",
                "document_lines",
                "documents",
                "assortment",
                "counterparties",
                "warehouses",
                "organizations",
                "employees",
            ):
                await conn.execute(f"DELETE FROM {tbl} WHERE tenant_id = %s", (tenant.id,))  # noqa: S608
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))


@pytest.mark.integration
async def test_p1_02_checkpoint_replay_lot_preservation_and_last_doc_delete(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    slug = f"p1chk-{uuid7().hex[-10:]}"
    tenant = await create_tenant(app_pool, TenantCreate(slug=slug, name="P1 Checkpoint"))

    try:
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org CP"))
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH CP"))
        sku = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="Lot SKU", tracking_type="LOT")
        )
        lot = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(name="Lot 1", kind="consignment", parent_id=sku.id),
        )

        t1 = datetime(2026, 3, 5, 10, 0, tzinfo=UTC)
        t2 = datetime(2026, 3, 15, 10, 0, tzinfo=UTC)
        t_back = datetime(2026, 3, 10, 10, 0, tzinfo=UTC)

        sup1 = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-CP-1",
                moment=t1,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        lot_id=lot.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )

        # Mid-month checkpoint at t1
        async with tenant_tx(app_pool, tenant.id) as conn:
            await generate_monthly_checkpoint(
                conn,
                tenant_id=tenant.id,
                warehouse_id=wh.id,
                assortment_id=sku.id,
                checkpoint_month=t1.date(),
            )

        # New movement after checkpoint, then backdated movement before t2
        dem = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-CP-1",
                moment=t2,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        lot_id=lot.id,
                        quantity=Qty(Decimal("4")),
                        price_minor=MinorMoney(200_0000),
                    )
                ],
            ),
        )
        sup_back = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-CP-BACK",
                moment=t_back,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        lot_id=lot.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(150_0000),
                    )
                ],
            ),
        )

        async with tenant_tx(app_pool, tenant.id) as conn:
            await conn.execute(
                "SELECT 1 FROM stock_balances WHERE tenant_id = %s AND warehouse_id = %s "
                "AND assortment_id = %s FOR UPDATE",
                (tenant.id, wh.id, sku.id),
            )
            await replay_sku_from_checkpoint(
                conn, tenant_id=tenant.id, warehouse_id=wh.id, assortment_id=sku.id
            )
            cur = await conn.execute(
                "SELECT lot_id, remaining_qty FROM fifo_cost_layers "
                "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                (tenant.id, wh.id, sku.id),
            )
            layers = await cur.fetchall()
            assert len(layers) == 2
            assert all(row[0] == lot.id for row in layers)

            bal_cur = await conn.execute(
                "SELECT stock_qty, total_cost_minor, last_moment, recalc_from "
                "FROM stock_balances WHERE tenant_id = %s AND warehouse_id = %s "
                "AND assortment_id = %s",
                (tenant.id, wh.id, sku.id),
            )
            bal = await bal_cur.fetchone()
            assert bal is not None
            assert Decimal(bal[0]) == Decimal("8")
            assert int(bal[1]) == 900_0000  # 6*100 + 2*150
            assert bal[2] == t2
            assert bal[3] is None

        # Delete all documents and verify clean zeroing on replay
        await delete_document(app_pool, tenant.id, dem.id)
        await delete_document(app_pool, tenant.id, sup_back.id)
        await delete_document(app_pool, tenant.id, sup1.id)

        async with tenant_tx(app_pool, tenant.id) as conn:
            await conn.execute(
                "SELECT 1 FROM stock_balances WHERE tenant_id = %s AND warehouse_id = %s "
                "AND assortment_id = %s FOR UPDATE",
                (tenant.id, wh.id, sku.id),
            )
            await replay_sku_from_checkpoint(
                conn, tenant_id=tenant.id, warehouse_id=wh.id, assortment_id=sku.id
            )
            cur = await conn.execute(
                "SELECT COUNT(*) FROM fifo_cost_layers "
                "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                (tenant.id, wh.id, sku.id),
            )
            cnt_row = await cur.fetchone()
            assert cnt_row is not None
            assert cnt_row[0] == 0

            bal_cur = await conn.execute(
                "SELECT stock_qty, total_cost_minor, last_moment, recalc_from "
                "FROM stock_balances WHERE tenant_id = %s AND warehouse_id = %s "
                "AND assortment_id = %s",
                (tenant.id, wh.id, sku.id),
            )
            bal = await bal_cur.fetchone()
            assert bal is not None
            assert Decimal(bal[0]) == Decimal("0")
            assert int(bal[1]) == 0
            assert bal[2] is None
            assert bal[3] is None
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            for tbl in (
                "monthly_cost_checkpoints",
                "fifo_cost_layers",
                "stock_ledger",
                "stock_balances",
                "stock_lot_slot_balances",
                "stock_sync_state",
                "document_lines",
                "documents",
                "assortment",
                "warehouses",
                "organizations",
            ):
                await conn.execute(f"DELETE FROM {tbl} WHERE tenant_id = %s", (tenant.id,))  # noqa: S608
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))


@pytest.mark.integration
async def test_p1_04_domain_bugs_fixed(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    slug = f"p1dom-{uuid7().hex[-10:]}"
    tenant = await create_tenant(app_pool, TenantCreate(slug=slug, name="P1 Domain"))

    try:
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org Dom"))
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH Dom"))
        sku_ser = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="Serial Item", tracking_type="SERIAL")
        )
        sku_reg = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Regular"))
        bundle1 = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="Bundle 1", kind="bundle")
        )
        bundle2 = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="Bundle 2", kind="bundle")
        )

        # Self/nested bundle must fail with code 3015
        with pytest.raises(BormoSkladError) as exc_self:
            await set_bundle_components(
                app_pool,
                tenant.id,
                bundle1.id,
                [BundleComponentInput(component_id=bundle1.id, quantity=Qty(Decimal("1")))],
            )
        assert exc_self.value.code == 3015

        with pytest.raises(BormoSkladError) as exc_nested:
            await set_bundle_components(
                app_pool,
                tenant.id,
                bundle1.id,
                [BundleComponentInput(component_id=bundle2.id, quantity=Qty(Decimal("1")))],
            )
        assert exc_nested.value.code == 3015

        # Serial code lifecycle: supply -> demand -> salesreturn allowed!
        t0 = datetime.now(UTC) - timedelta(days=3)
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-SER-1",
                moment=t0,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_ser.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(100_0000),
                        tracking_codes=["SN-001"],
                    )
                ],
            ),
        )
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-SER-1",
                moment=t0 + timedelta(hours=1),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_ser.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(200_0000),
                        tracking_codes=["SN-001"],
                    )
                ],
            ),
        )
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="salesreturn",
                doc_number="RET-SER-1",
                moment=t0 + timedelta(hours=2),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_ser.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(200_0000),
                        tracking_codes=["SN-001"],
                    )
                ],
            ),
        )

        # full_warehouse_count=True catches uncounted stock as loss
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-REG-1",
                moment=t0,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_reg.id,
                        quantity=Qty(Decimal("5")),
                        price_minor=MinorMoney(50_0000),
                    )
                ],
            ),
        )
        discs = await compute_inventory_discrepancies(
            app_pool,
            tenant.id,
            wh.id,
            [CountedSlotItem(assortment_id=sku_ser.id, counted_qty=Decimal("1"))],
            full_warehouse_count=True,
        )
        losses = [d for d in discs if d.assortment_id == sku_reg.id]
        assert len(losses) == 1
        assert losses[0].action == "loss"
        assert losses[0].delta_qty == Decimal("5")
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            for tbl in (
                "bundle_components",
                "fifo_cost_layers",
                "stock_ledger",
                "stock_balances",
                "stock_sync_state",
                "document_lines",
                "documents",
                "assortment",
                "warehouses",
                "organizations",
            ):
                await conn.execute(f"DELETE FROM {tbl} WHERE tenant_id = %s", (tenant.id,))  # noqa: S608
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
