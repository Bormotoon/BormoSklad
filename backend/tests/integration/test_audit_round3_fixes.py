"""Integration tests for Audit Round 3 fixes (bundle/move replay, reserves, PDF, v2 APIs, Remap)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import bormosklad_core
import orjson
import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import create_db_pool, tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    BundleComponentInput,
    OrganizationCreate,
    WarehouseCreate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_organization,
    create_warehouse,
)
from bormosklad.modules.costing.checkpoints import generate_monthly_checkpoint
from bormosklad.modules.costing.replay import replay_sku_from_checkpoint
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.docs.service import get_document
from bormosklad.modules.iam.rbac import EmployeeCreate, check_employee_abac, create_employee
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.inventory.repository import lock_stock_balances
from bormosklad.services.posting import create_document, delete_document
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_bundle_and_move_backdated_replay_and_reserve_symmetry(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"r3-{uuid7().hex[:8]}", name="Round3 Tenant"),
    )
    try:
        wh1 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH1"))
        wh2 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH2"))
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org R3"))
        comp = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Component"))
        bundle = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(
                kind="bundle",
                name="Gift Box",
                bundle_overhead_minor=MinorMoney(50_0000),
            ),
        )
        from bormosklad.modules.catalog.repository import set_bundle_components

        async with tenant_tx(app_pool, tenant.id) as conn:
            await set_bundle_components(
                conn,
                tenant.id,
                bundle.id,
                [BundleComponentInput(component_id=comp.id, quantity=Qty(Decimal("2")))],
            )

        t_early = datetime(2026, 5, 1, 10, 0, tzinfo=UTC)
        t_mid = datetime(2026, 5, 2, 10, 0, tzinfo=UTC)
        t_late = datetime(2026, 5, 3, 10, 0, tzinfo=UTC)

        # 1. Sell bundle into negative at t_mid -> computed_cost_minor = 0 (plus overhead 50)
        dem_bundle = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-BND-1",
                moment=t_mid,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=bundle.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(500_0000),
                    )
                ],
            ),
        )
        assert dem_bundle.positions[0].computed_cost_minor == 50_0000

        # 2. Backdated supply of component at t_early (100 RUB/unit -> 200 RUB for bundle)
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-EARLY",
                moment=t_early,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=comp.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )

        # Checkpoint MUST skip dirty balance (recalc_from IS NOT NULL)
        async with tenant_tx(app_pool, tenant.id) as conn:
            await generate_monthly_checkpoint(
                conn,
                tenant_id=tenant.id,
                warehouse_id=wh1.id,
                assortment_id=comp.id,
                checkpoint_month=t_late.date(),
            )
            cur = await conn.execute(
                "SELECT COUNT(*) FROM monthly_cost_checkpoints "
                "WHERE tenant_id = %s AND assortment_id = %s AND is_dirty = FALSE",
                (tenant.id, comp.id),
            )
            row = await cur.fetchone()
            assert row is not None
            assert row[0] == 0

        # Move 2 units of comp from wh1 -> wh2 at t_late (before replay, cost=0)
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="move",
                doc_number="MOV-1",
                moment=t_late,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                target_wh_id=wh2.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=comp.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(0),
                    )
                ],
            ),
        )

        # Replay wh1 -> updates bundle line to 200 + 50 = 250 RUB AND cascades move cost to wh2!
        async with tenant_tx(app_pool, tenant.id) as conn:
            await lock_stock_balances(conn, tenant.id, [(wh1.id, comp.id)])
            await replay_sku_from_checkpoint(
                conn, tenant_id=tenant.id, warehouse_id=wh1.id, assortment_id=comp.id
            )
        refreshed_dem = await get_document(app_pool, tenant.id, dem_bundle.id)
        assert refreshed_dem is not None
        assert refreshed_dem.positions[0].computed_cost_minor == 250_0000

        async with tenant_tx(app_pool, tenant.id) as conn:
            await lock_stock_balances(conn, tenant.id, [(wh2.id, comp.id)])
            await replay_sku_from_checkpoint(
                conn, tenant_id=tenant.id, warehouse_id=wh2.id, assortment_id=comp.id
            )
            bal_cur = await conn.execute(
                "SELECT total_cost_minor FROM stock_balances "
                "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                (tenant.id, wh2.id, comp.id),
            )
            bal_row = await bal_cur.fetchone()
            assert bal_row is not None
            assert bal_row[0] == 200_0000

        # 3. Reserve symmetry: customerorder (reserve 3) -> linked demand -> delete -> reserve=3
        order = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="customerorder",
                doc_number="ORD-SYM-1",
                moment=t_late,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                reserve_mode="ALL",
                positions=[
                    DocumentLineCreate(
                        assortment_id=comp.id,
                        quantity=Qty(Decimal("3")),
                        price_minor=MinorMoney(150_0000),
                    )
                ],
            ),
        )
        dem_ord = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-SYM-1",
                moment=t_late + timedelta(hours=1),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                linked_parent_doc_ids=[order.id],
                positions=[
                    DocumentLineCreate(
                        assortment_id=comp.id,
                        quantity=Qty(Decimal("3")),
                        price_minor=MinorMoney(150_0000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            r1 = await (
                await conn.execute(
                    "SELECT reserve_qty FROM stock_balances "
                    "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                    (tenant.id, wh1.id, comp.id),
                )
            ).fetchone()
            assert r1 is not None
            assert Decimal(r1[0]) == Decimal("0")

        await delete_document(app_pool, tenant.id, dem_ord.id)
        async with tenant_tx(app_pool, tenant.id) as conn:
            r2 = await (
                await conn.execute(
                    "SELECT reserve_qty FROM stock_balances "
                    "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                    (tenant.id, wh1.id, comp.id),
                )
            ).fetchone()
            assert r2 is not None
            assert Decimal(r2[0]) == Decimal("3")
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM document_commitment_releases WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM document_links WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,))
            await conn.execute(
                "DELETE FROM monthly_cost_checkpoints WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM bundle_components WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))


@pytest.mark.unit
def test_pdf_never_prints_cost_and_supports_multipage() -> None:
    positions = [
        {
            "assortment_name": f"Товар {i}",
            "quantity": "2",
            "price_minor": 500_0000,  # 500 RUB -> line selling sum = 1000.00 RUB
            "computed_cost_minor": 123_4500,  # 123.45 RUB internal cost must NEVER appear
        }
        for i in range(60)
    ]
    payload = orjson.dumps(
        {
            "doc_number": "УПД-99",
            "moment": "2026-12-03",
            "organization_name": "ООО Тест",
            "counterparty_name": "ООО Клиент",
            "sum_minor": 60_000_0000,
            "positions": positions,
        }
    ).decode("utf-8")
    pdf = bytes(bormosklad_core.render_document_pdf("upd", payload))
    assert b"/Count 2" in pdf or b"/Count 3" in pdf  # 68 lines -> multipage (2-3 pages)
    assert b"123.45 RUB" not in pdf
    import shutil
    import subprocess
    import tempfile

    pdftotext_bin = shutil.which("pdftotext")
    if pdftotext_bin:
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(pdf)
            f.flush()
            text = subprocess.run(  # noqa: S603
                [pdftotext_bin, f.name, "-"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
        assert "1000.00 RUB" in text
        assert "123.45 RUB" not in text


@pytest.mark.integration
async def test_v2_new_routers_remap_webhook_route_and_archived_emp(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    app = create_app()
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    tenant_id = None
    async with pool:
        app.state.db_pool = pool
        tenant = await create_tenant(
            pool, TenantCreate(slug=f"v2r3-{uuid7().hex[:8]}", name="V2R3")
        )
        tenant_id = tenant.id
        emp = await create_employee(
            pool, tenant_id, EmployeeCreate(name="Emp", login="emp", password="password123")
        )
        # Archive employee -> check_employee_abac must reject
        async with tenant_tx(pool, tenant_id) as conn:
            await conn.execute(
                "UPDATE employees SET archived = TRUE WHERE tenant_id = %s AND id = %s",
                (tenant_id, emp.id),
            )
            with pytest.raises(Exception, match="Employee not found"):
                await check_employee_abac(conn, tenant_id=tenant_id, employee_id=emp.id)

        tok = issue_scoped_token(tenant_id=tenant_id, can_view_cost=True, scopes=("*",))
        headers = {"Authorization": f"Bearer {tok}"}

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Remap /entity/webhook must NOT be shadowed by /entity/{entity_type}
            wh_r = await client.get("/api/remap/1.2/entity/webhook", headers=headers)
            assert wh_r.status_code == 200
            assert "rows" in wh_r.json()

            # /api/v2/finance/cashflow, /api/v2/iam/audit, /api/v2/integrations/printing/labels
            cf_r = await client.get("/api/v2/finance/cashflow", headers=headers)
            assert cf_r.status_code == 200
            au_r = await client.get("/api/v2/iam/audit", headers=headers)
            assert au_r.status_code == 200
            lbl_r = await client.post(
                "/api/v2/integrations/printing/labels",
                json={"lang": "zpl", "title": "Tea", "barcode_data": "01046"},
                headers=headers,
            )
            assert lbl_r.status_code == 200
            assert "^XA" in lbl_r.text

            # New v2 catalog & docs endpoints
            fld_r = await client.post(
                "/api/v2/catalog/folders",
                json={"name": "Beverages"},
                headers=headers,
            )
            assert fld_r.status_code == 201
            pt_r = await client.post(
                "/api/v2/catalog/price-types",
                json={"name": "Wholesale"},
                headers=headers,
            )
            assert pt_r.status_code == 201
            st_r = await client.post(
                "/api/v2/documents/states",
                json={"doc_type": "demand", "name": "Shipped", "state_type": "Regular"},
                headers=headers,
            )
            assert st_r.status_code == 201

            # POS store/negative stock validation + counterparty settlements report
            wh_r = await client.post(
                "/api/v2/catalog/warehouses",
                json={"name": "POS WH"},
                headers=headers,
            )
            org_r = await client.post(
                "/api/v2/catalog/organizations",
                json={"name": "POS Org"},
                headers=headers,
            )
            sku_r = await client.post(
                "/api/v2/catalog/assortment",
                json={"name": "Espresso", "item_type": "PRODUCT", "sale_price_minor": 200_0000},
                headers=headers,
            )
            wh_id = wh_r.json()["id"]
            org_id = org_r.json()["id"]
            sku_id = sku_r.json()["id"]
            store_r = await client.post(
                "/api/posap/1.0/entity/retailstore",
                json={
                    "name": "Cafe POS",
                    "warehouse_id": wh_id,
                    "organization_id": org_id,
                    "allow_negative_stock": False,
                },
                headers=headers,
            )
            assert store_r.status_code == 200
            shift_r = await client.post(
                "/api/posap/1.0/entity/retailshift",
                json={"retail_store_id": store_r.json()["id"], "opening_cash_minor": 0},
                headers=headers,
            )
            assert shift_r.status_code == 200
            shift_id = shift_r.json()["id"]

            # Selling out-of-stock item with allow_negative_stock=False must return 409
            neg_r = await client.post(
                "/api/posap/1.0/entity/retaildemand",
                json={
                    "retail_shift_id": shift_id,
                    "organization_id": org_id,
                    "warehouse_id": wh_id,
                    "doc_number": "POS-NEG-1",
                    "lines": [{"assortment_id": sku_id, "quantity": "1", "price_minor": 200_0000}],
                },
                headers=headers,
            )
            assert neg_r.status_code == 409

            cp_rep = await client.get("/api/remap/1.2/report/counterparty", headers=headers)
            assert cp_rep.status_code == 200
            assert "rows" in cp_rep.json()

    async with admin_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM retail_shifts WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM retail_stores WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM document_states WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM price_types WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM product_folders WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM employees WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))
