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


@pytest.mark.integration
async def test_f2_02_checkpoint_cutoff_invalidation(
    admin_pool: AsyncConnectionPool[AsyncConnection],
    app_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """Verify F2-02: checkpoint cutoff_moment=2026-04-02 invalidated by 2026-04-01 doc."""
    from datetime import date

    from bormosklad.core.db import tenant_tx
    from bormosklad.modules.costing.checkpoints import generate_monthly_checkpoint
    from bormosklad.modules.costing.replay import replay_sku_from_checkpoint

    tenant = await create_tenant(
        admin_pool, TenantCreate(name="F2-02 Tenant", slug=f"f2-02-{uuid7().hex[:8]}")
    )
    try:
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org F2-02"))
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH F2-02"))
        sku = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="SKU F2-02", kind="product")
        )
        t_apr02 = datetime(2026, 4, 2, 10, 0, tzinfo=UTC)
        t_apr01 = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)

        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-APR02",
                moment=t_apr02,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("5")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            await generate_monthly_checkpoint(
                conn,
                tenant_id=tenant.id,
                warehouse_id=wh.id,
                assortment_id=sku.id,
                checkpoint_month=date(2026, 4, 1),
            )

        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-APR01",
                moment=t_apr01,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("3")),
                        price_minor=MinorMoney(200_0000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            row = await (
                await conn.execute(
                    """
                    SELECT is_dirty FROM monthly_cost_checkpoints
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                      AND checkpoint_month = %s
                    """,
                    (tenant.id, wh.id, sku.id, date(2026, 4, 1)),
                )
            ).fetchone()
            assert row is not None
            assert row[0] is True

            await replay_sku_from_checkpoint(
                conn,
                tenant_id=tenant.id,
                warehouse_id=wh.id,
                assortment_id=sku.id,
            )
            bal = await (
                await conn.execute(
                    """
                    SELECT stock_qty, total_cost_minor
                    FROM stock_balances
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (tenant.id, wh.id, sku.id),
                )
            ).fetchone()
            assert bal is not None
            assert Decimal(bal[0]) == Decimal("8")
            assert int(bal[1]) == 1100_0000
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            for tbl in (
                "monthly_cost_checkpoints",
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


@pytest.mark.integration
async def test_f2_03_posting_returns_currency_fefo_move_closed_sync(
    admin_pool: AsyncConnectionPool[AsyncConnection],
    app_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """Verify F2-03: returns, currency_rate, FEFO expiry, serial move, closed period, sync."""
    from datetime import date, timedelta

    from bormosklad.core.db import tenant_tx
    from bormosklad.core.errors import ClosedPeriodError
    from bormosklad.modules.docs.schemas import DocumentUpdate
    from bormosklad.modules.iam.rbac import set_closed_period
    from bormosklad.services.posting import delete_document, unpost_document_in_tx, update_document

    tenant = await create_tenant(
        admin_pool, TenantCreate(name="F2-03 Tenant", slug=f"f2-03-{uuid7().hex[:8]}")
    )
    try:
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org F2-03"))
        wh1 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH1 F2-03"))
        wh2 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH2 F2-03"))
        sku = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="SKU F2-03", kind="product")
        )
        lot = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(name="Lot F2-03", kind="consignment", expiry_date=date(2027, 1, 15)),
        )
        sku_ser = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(name="Serial F2-03", kind="product", tracking_type="SERIAL"),
        )
        t0 = datetime(2026, 5, 1, 10, 0, tzinfo=UTC)

        sup = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-FX",
                moment=t0,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                currency_rate=Decimal("90"),
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(100_0000),
                    ),
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        lot_id=lot.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(1_0000),
                    ),
                ],
            ),
        )
        assert sup.positions[0].computed_cost_minor == 18_000_0000
        async with admin_pool.connection() as conn:
            lot_layer = await (
                await conn.execute(
                    "SELECT expiry_date FROM fifo_cost_layers WHERE tenant_id = %s AND lot_id = %s",
                    (tenant.id, lot.id),
                )
            ).fetchone()
            assert lot_layer is not None
            assert lot_layer[0] == date(2027, 1, 15)

        sku_ret = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="Ret SKU", kind="product")
        )
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-RET-1",
                moment=t0 + timedelta(minutes=1),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_ret.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-RET-1",
                moment=t0 + timedelta(minutes=2),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_ret.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(500_0000),
                    )
                ],
            ),
        )
        ret = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="salesreturn",
                doc_number="SRET-1",
                moment=t0 + timedelta(minutes=3),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_ret.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(500_0000),
                    )
                ],
            ),
        )
        assert ret.positions[0].computed_cost_minor == 100_0000

        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-SER",
                moment=t0 + timedelta(minutes=4),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_ser.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(50_0000),
                        tracking_codes=["SER-001"],
                    )
                ],
            ),
        )
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="move",
                doc_number="MOV-SER",
                moment=t0 + timedelta(minutes=5),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                target_wh_id=wh2.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_ser.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(0),
                        tracking_codes=["SER-001"],
                    )
                ],
            ),
        )
        dem_ser = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-SER-WH2",
                moment=t0 + timedelta(minutes=6),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh2.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_ser.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(100_0000),
                        tracking_codes=["SER-001"],
                    )
                ],
            ),
        )
        assert dem_ser.positions[0].computed_cost_minor == 50_0000

        from bormosklad.modules.integrations.marketplaces.state_table import (
            create_marketplace_channel,
        )

        ch = await create_marketplace_channel(
            app_pool,
            tenant.id,
            provider="ozon",
            name="Ozon F2-03",
            warehouse_id=wh1.id,
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            await conn.execute(
                """
                INSERT INTO stock_sync_state (
                    tenant_id, channel_id, warehouse_id, assortment_id, external_sku, version
                ) VALUES (%s, %s, %s, %s, %s, 1)
                """,
                (tenant.id, ch.id, wh1.id, sku.id, "SKU-F203"),
            )

        co = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="customerorder",
                doc_number="CO-SYNC",
                moment=t0 + timedelta(minutes=7),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                reserve_mode="ALL",
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(200_0000),
                    )
                ],
            ),
        )
        async with admin_pool.connection() as conn:
            v1_row = await (
                await conn.execute(
                    """
                    SELECT version FROM stock_sync_state
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (tenant.id, wh1.id, sku.id),
                )
            ).fetchone()
            assert v1_row is not None
            v1 = int(v1_row[0])

        async with tenant_tx(app_pool, tenant.id) as conn:
            await unpost_document_in_tx(conn, tenant.id, co)
        async with admin_pool.connection() as conn:
            v2_row = await (
                await conn.execute(
                    """
                    SELECT version FROM stock_sync_state
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (tenant.id, wh1.id, sku.id),
                )
            ).fetchone()
            assert v2_row is not None
            assert int(v2_row[0]) > v1

        await set_closed_period(admin_pool, tenant.id, "supply", t0 + timedelta(hours=1))
        with pytest.raises(ClosedPeriodError):
            await update_document(
                app_pool,
                tenant.id,
                sup.id,
                DocumentUpdate(moment=t0 + timedelta(days=10)),
            )
        with pytest.raises(ClosedPeriodError):
            await delete_document(app_pool, tenant.id, sup.id)
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            for tbl in (
                "stock_lot_slot_balances",
                "fifo_cost_layers",
                "stock_ledger",
                "stock_balances",
                "stock_sync_state",
                "marketplace_channels",
                "document_lines",
                "documents",
                "assortment",
                "warehouses",
                "organizations",
            ):
                await conn.execute(f"DELETE FROM {tbl} WHERE tenant_id = %s", (tenant.id,))  # noqa: S608
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))


@pytest.mark.integration
async def test_f2_04_profitability_employee_owner_isolation(
    admin_pool: AsyncConnectionPool[AsyncConnection],
    app_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """Verify F2-04: demand stays on demand owner; linked return maps to demand owner."""
    from datetime import timedelta

    from bormosklad.core.db import tenant_tx
    from bormosklad.modules.docs.repository import link_documents
    from bormosklad.modules.iam.rbac import EmployeeCreate, create_employee
    from bormosklad.modules.reporting.service import get_profitability_report

    tenant = await create_tenant(
        admin_pool, TenantCreate(name="F2-04 Tenant", slug=f"f2-04-{uuid7().hex[:8]}")
    )
    try:
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org F2-04"))
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH F2-04"))
        sku = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="SKU F2-04", kind="product")
        )
        mgr_a = await create_employee(
            app_pool,
            tenant.id,
            EmployeeCreate(login="mgr_a", password="password-a", name="Manager A"),
        )
        mgr_b = await create_employee(
            app_pool,
            tenant.id,
            EmployeeCreate(login="mgr_b", password="password-b", name="Manager B"),
        )
        cash_c = await create_employee(
            app_pool,
            tenant.id,
            EmployeeCreate(login="cash_c", password="password-c", name="Cashier C"),
        )
        t0 = datetime(2026, 6, 1, 10, 0, tzinfo=UTC)

        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-F204",
                moment=t0,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )
        co = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="customerorder",
                doc_number="CO-F204",
                moment=t0 + timedelta(minutes=1),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                owner_id=mgr_a.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("3")),
                        price_minor=MinorMoney(300_0000),
                    )
                ],
            ),
        )
        dem = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-F204",
                moment=t0 + timedelta(minutes=2),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                owner_id=mgr_b.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("3")),
                        price_minor=MinorMoney(300_0000),
                    )
                ],
            ),
        )
        ret = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="salesreturn",
                doc_number="RET-F204",
                moment=t0 + timedelta(minutes=3),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                owner_id=cash_c.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(300_0000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            await link_documents(conn, tenant.id, parent_doc_id=co.id, child_doc_id=dem.id)
            await link_documents(conn, tenant.id, parent_doc_id=dem.id, child_doc_id=ret.id)

        rows = await get_profitability_report(
            app_pool,
            tenant.id,
            t0 - timedelta(days=1),
            t0 + timedelta(days=1),
            group_by="employee",
        )
        by_id = {r.group_id: r for r in rows}
        assert mgr_a.id not in by_id
        assert cash_c.id not in by_id
        assert mgr_b.id in by_id
        assert by_id[mgr_b.id].revenue_minor == 600_0000
        assert by_id[mgr_b.id].cogs_minor == 200_0000
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            for tbl in (
                "document_links",
                "fifo_cost_layers",
                "stock_ledger",
                "stock_balances",
                "stock_sync_state",
                "document_lines",
                "documents",
                "assortment",
                "warehouses",
                "organizations",
                "employees",
            ):
                await conn.execute(f"DELETE FROM {tbl} WHERE tenant_id = %s", (tenant.id,))  # noqa: S608
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
