"""Integration tests for Phase 3: POS 1.0, Fiscal 1.0, Chestny ZNAK, CommerceML 2.0, Vendor API."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import create_db_pool, tenant_tx
from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, OrganizationCreate, WarehouseCreate
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_organization,
    create_warehouse,
)
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.integrations.commerceml.exchange import (
    CommerceMLOrder,
    export_commerceml_catalog,
    export_commerceml_orders,
    parse_commerceml_catalog,
    parse_commerceml_orders,
)
from bormosklad.modules.integrations.vendor_api import issue_vendor_jwt
from bormosklad.modules.retail.marking import StubGisMtClient, validate_datamatrix_permissive
from bormosklad.modules.retail.service import build_fiscal_signature
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_phase3_pos_fiscal_marking_commerceml_and_vendor(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    # 1. Chestny ZNAK 1.5s timeout -> Local Module fallback
    slow_client = StubGisMtClient(delay_sec=2.0)
    res_fallback = await validate_datamatrix_permissive(
        "010460000000000121abc",
        online_client=slow_client,
        allow_offline_structural_fallback=True,
    )
    assert res_fallback.source == "LOCAL_MODULE_FALLBACK"
    assert res_fallback.valid is True

    # 2. Fiscal signature
    sig = build_fiscal_signature("acc-1", b"{}", "secret")
    assert len(sig) > 10

    # 3. CommerceML 2.0 round-trip
    imp_xml, off_xml = export_commerceml_catalog(
        [
            {
                "id": "sku-1",
                "name": "Tea",
                "article": "T-1",
                "sale_prices": [{"value": 100_00}],
            }
        ]
    )
    parsed_items = parse_commerceml_catalog(imp_xml, off_xml)
    assert len(parsed_items) == 1
    assert parsed_items[0].price_minor == 100_0000

    ord_xml = export_commerceml_orders(
        [CommerceMLOrder(external_id="o1", doc_number="ORD-1", sum_minor=MinorMoney(500_0000))]
    )
    parsed_orders = parse_commerceml_orders(ord_xml)
    assert parsed_orders[0].sum_minor == 500_0000

    # 4. POS API 1.0 + Vendor API 1.0 (JTI replay protection)
    from bormosklad.api.pos10.router import get_marking_clients

    app = create_app()
    app.dependency_overrides[get_marking_clients] = lambda: (StubGisMtClient(valid=True), None)
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    async with pool:
        app.state.db_pool = pool
        tenant = await create_tenant(
            pool, TenantCreate(slug=f"pos-{uuid7().hex[:8]}", name="POS Tenant")
        )
        try:
            wh = await create_warehouse(pool, tenant.id, WarehouseCreate(name="POS WH"))
            org = await create_organization(pool, tenant.id, OrganizationCreate(name="Org POS"))
            sku = await create_assortment(pool, tenant.id, AssortmentCreate(name="Latte"))
            tok = issue_scoped_token(tenant_id=tenant.id)
            headers = {"Authorization": f"Bearer {tok}"}

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                store = (
                    await c.post(
                        "/api/posap/1.0/entity/retailstore",
                        json={
                            "name": "Cafe 1",
                            "warehouse_id": str(wh.id),
                            "organization_id": str(org.id),
                        },
                        headers=headers,
                    )
                ).json()
                shift = (
                    await c.post(
                        "/api/posap/1.0/entity/retailshift",
                        json={"retail_store_id": store["id"], "opening_cash_minor": 100_0000},
                        headers=headers,
                    )
                ).json()
                sale_r = await c.post(
                    "/api/posap/1.0/entity/retaildemand",
                    json={
                        "retail_shift_id": shift["id"],
                        "organization_id": str(org.id),
                        "warehouse_id": str(wh.id),
                        "doc_number": "CHK-001",
                        "lines": [
                            {
                                "assortment_id": str(sku.id),
                                "quantity": "1",
                                "price_minor": 250_0000,
                                "datamatrix": "010460000000000121abc",
                            }
                        ],
                    },
                    headers=headers,
                )
                assert sale_r.status_code == 200
                assert sale_r.json()["fiscal_receipt"]["receipt_zip_b64"]

                close_r = await c.put(
                    f"/api/posap/1.0/entity/retailshift/{shift['id']}/close",
                    json={"closing_cash_minor": 350_0000},
                    headers=headers,
                )
                assert close_r.status_code == 200
                assert close_r.json()["status"] == "CLOSED"

                # Cash op on closed shift must be rejected
                closed_cash_r = await c.post(
                    "/api/posap/1.0/entity/retaildrawercashin",
                    json={"retail_shift_id": shift["id"], "amount_minor": 100_0000},
                    headers=headers,
                )
                assert closed_cash_r.status_code == 400

                # Vendor API 1.0 install + JTI replay block
                v_jwt = issue_vendor_jwt(app_uid="my-app", tenant_id=tenant.id)
                v_r = await c.put(
                    "/api/vendor/1.0/apps/my-app",
                    json={
                        "app_uid": "my-app",
                        "name": "My Widget",
                        "tenant_id": str(tenant.id),
                        "widgets": [{"name": "Sidebar", "url": "https://app.test/w"}],
                    },
                    headers={"Authorization": f"Bearer {v_jwt}"},
                )
                assert v_r.status_code == 200
                assert v_r.json()["status"] == "ACTIVE"

                # Replaying same JTI must fail with 403
                v_replay = await c.put(
                    "/api/vendor/1.0/apps/my-app",
                    json={
                        "app_uid": "my-app",
                        "name": "My Widget",
                        "tenant_id": str(tenant.id),
                    },
                    headers={"Authorization": f"Bearer {v_jwt}"},
                )
                assert v_replay.status_code == 403

                # Context key resolution
                ctx_key = f"ctx-{uuid7().hex[:8]}"
                async with tenant_tx(pool, tenant.id) as conn:
                    await conn.execute(
                        """
                        INSERT INTO vendor_context_keys (
                            context_key, tenant_id, app_uid, entity_type
                        ) VALUES (%s, %s, 'my-app', 'demand')
                        """,
                        (ctx_key, tenant.id),
                    )
                v_jwt2 = issue_vendor_jwt(app_uid="my-app", tenant_id=tenant.id)
                ctx_r = await c.post(
                    f"/api/vendor/1.0/context/{ctx_key}",
                    headers={"Authorization": f"Bearer {v_jwt2}"},
                )
                assert ctx_r.status_code == 200
                assert ctx_r.json()["entityType"] == "demand"
        finally:
            async with admin_pool.connection() as conn, conn.transaction():
                await conn.execute(
                    "DELETE FROM vendor_context_keys WHERE tenant_id = %s", (tenant.id,)
                )
                await conn.execute("DELETE FROM vendor_apps WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM fiscal_receipts WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM retail_shifts WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM retail_stores WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
