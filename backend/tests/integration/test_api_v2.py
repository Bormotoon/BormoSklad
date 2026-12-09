"""Integration tests for native REST/OpenAPI 3.1 API (/api/v2/)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.core.config import get_settings
from bormosklad.core.db import create_db_pool
from bormosklad.core.uuid7 import uuid7
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_api_v2_full_flow_with_cursor_pagination_and_idempotency(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    app = create_app()
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    tenant_id: str | None = None

    async with pool:
        app.state.db_pool = pool
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # OpenAPI 3.1 schema
            oa = await client.get("/api/v2/openapi.json")
            assert oa.status_code == 200
            assert oa.json()["openapi"].startswith("3.1")

            # Create tenant + issue token
            admin_headers = {"X-Admin-Key": get_settings().admin_api_key}
            slug = f"api-v2-{uuid7().hex[:8]}"
            t_resp = await client.post(
                "/api/v2/iam/tenants",
                json={"slug": slug, "name": "API v2 Tenant"},
                headers=admin_headers,
            )
            assert t_resp.status_code == 201
            tenant_id = t_resp.json()["id"]

            tok_resp = await client.post(
                "/api/v2/iam/tokens",
                json={"tenant_id": tenant_id, "can_view_cost": True},
                headers=admin_headers,
            )
            assert tok_resp.status_code == 200
            headers = {"Authorization": f"Bearer {tok_resp.json()['access_token']}"}

            # Create org, wh, 2 assortment items
            org_r = await client.post(
                "/api/v2/catalog/organizations",
                json={"name": "Org V2"},
                headers=headers,
            )
            assert org_r.status_code == 201
            org_id = org_r.json()["id"]

            wh_r = await client.post(
                "/api/v2/catalog/warehouses",
                json={"name": "WH V2"},
                headers=headers,
            )
            assert wh_r.status_code == 201
            wh_id = wh_r.json()["id"]

            sku1_r = await client.post(
                "/api/v2/catalog/assortment",
                json={"name": "Item 1"},
                headers=headers,
            )
            sku2_r = await client.post(
                "/api/v2/catalog/assortment",
                json={"name": "Item 2"},
                headers=headers,
            )
            assert sku1_r.status_code == 201
            assert sku2_r.status_code == 201
            sku1_id = sku1_r.json()["id"]

            # Cursor pagination limit=1
            page1 = await client.get("/api/v2/catalog/assortment?limit=1", headers=headers)
            assert page1.status_code == 200
            assert len(page1.json()["items"]) == 1
            cursor = page1.json()["next_cursor"]
            assert cursor is not None
            page2 = await client.get(
                f"/api/v2/catalog/assortment?limit=1&after_id={cursor}", headers=headers
            )
            assert len(page2.json()["items"]) == 1

            # Create supply with Idempotency-Key
            idem_key = str(uuid7())
            doc_resp = await client.post(
                "/api/v2/documents",
                json={
                    "doc_type": "supply",
                    "doc_number": "V2-SUP-1",
                    "applicable": True,
                    "organization_id": org_id,
                    "warehouse_id": wh_id,
                    "positions": [
                        {
                            "assortment_id": sku1_id,
                            "quantity": "5.000000",
                            "price_minor": 1000000,
                        }
                    ],
                },
                headers={**headers, "Idempotency-Key": idem_key},
            )
            assert doc_resp.status_code == 201
            doc_id = doc_resp.json()["id"]

            doc_dup = await client.post(
                "/api/v2/documents",
                json={
                    "doc_type": "supply",
                    "doc_number": "V2-SUP-1",
                    "applicable": True,
                    "organization_id": org_id,
                    "warehouse_id": wh_id,
                    "positions": [],
                },
                headers={**headers, "Idempotency-Key": idem_key},
            )
            assert doc_dup.status_code == 201
            assert doc_dup.json()["id"] == doc_id

            # Balances and ledger
            bal_r = await client.get("/api/v2/inventory/balances", headers=headers)
            assert bal_r.status_code == 200
            assert len(bal_r.json()) == 1
            assert bal_r.json()[0]["stock_qty"] == "5.000000"

            led_r = await client.get("/api/v2/inventory/ledger", headers=headers)
            assert led_r.status_code == 200
            assert len(led_r.json()["items"]) == 1

            # R5-05: Finance, MRP, IAM, Retail GET endpoints + cost masking
            pay_r = await client.get("/api/v2/finance/payments", headers=headers)
            assert pay_r.status_code == 200
            assert isinstance(pay_r.json(), list)

            plan_create = await client.post(
                "/api/v2/mrp/plans",
                json={
                    "name": "Plan V2",
                    "materials": [],
                    "products": [],
                    "processing_overhead_minor": 50000,
                },
                headers=headers,
            )
            assert plan_create.status_code == 201
            plans_r = await client.get("/api/v2/mrp/plans", headers=headers)
            assert plans_r.status_code == 200
            assert len(plans_r.json()) == 1
            boms_r = await client.get("/api/v2/mrp/boms", headers=headers)
            assert boms_r.status_code == 200

            nocost_tok_r = await client.post(
                "/api/v2/iam/tokens",
                json={"tenant_id": tenant_id, "can_view_cost": False},
                headers=admin_headers,
            )
            assert nocost_tok_r.status_code == 200
            nocost_headers = {"Authorization": f"Bearer {nocost_tok_r.json()['access_token']}"}
            plans_nocost = await client.get("/api/v2/mrp/plans", headers=nocost_headers)
            assert plans_nocost.status_code == 200
            assert "processing_overhead_minor" not in plans_nocost.json()[0]

            tasks_r = await client.get("/api/v2/mrp/tasks", headers=headers)
            assert tasks_r.status_code == 200
            po_r = await client.get("/api/v2/mrp/production-orders", headers=headers)
            assert po_r.status_code == 200

            emps_r = await client.get("/api/v2/iam/employees", headers=headers)
            assert emps_r.status_code == 200
            roles_r = await client.get("/api/v2/iam/roles", headers=headers)
            assert roles_r.status_code == 200

            store_create = await client.post(
                "/api/v2/retail/stores",
                json={"name": "POS V2", "warehouse_id": wh_id, "organization_id": org_id},
                headers=headers,
            )
            assert store_create.status_code == 201
            stores_r = await client.get("/api/v2/retail/stores", headers=headers)
            assert stores_r.status_code == 200
            assert len(stores_r.json()) == 1
            shifts_r = await client.get("/api/v2/retail/shifts", headers=headers)
            assert shifts_r.status_code == 200

            pos_stores_r = await client.get("/api/posap/1.0/entity/retailstore", headers=headers)
            assert pos_stores_r.status_code == 200
            pos_shifts_r = await client.get("/api/posap/1.0/entity/retailshift", headers=headers)
            assert pos_shifts_r.status_code == 200

    if tenant_id is not None:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM retail_stores WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM processing_plans WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))
