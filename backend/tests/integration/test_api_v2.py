"""Integration tests for native REST/OpenAPI 3.1 API (/api/v2/)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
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


@pytest.mark.integration
async def test_t2_2_indexes_explain_and_ledger_composite_cursor(
    admin_pool: AsyncConnectionPool[AsyncConnection],
    app_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """Verify T2.2 EXPLAIN index usage and (after_moment, after_seq_id) ledger cursor."""
    async with admin_pool.connection() as conn, conn.transaction():
        await conn.execute("SET LOCAL enable_seqscan = off")
        p1_rows = await (
            await conn.execute(
                "EXPLAIN SELECT id FROM assortment WHERE barcodes @> '[\"4600000000001\"]'::jsonb"
            )
        ).fetchall()
    p1 = "\n".join(str(r[0]) for r in p1_rows)
    assert "idx_assortment_barcodes_gin" in p1, f"Missing GIN barcode index scan:\n{p1}"

    async with app_pool.connection() as conn:
        await conn.execute("SET LOCAL enable_seqscan = off")
        tenant_id = uuid7()
        await conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))

        p2_rows = await (
            await conn.execute(
                "EXPLAIN SELECT child_doc_id FROM document_links "
                "WHERE tenant_id = %s AND child_doc_id = %s",
                (tenant_id, uuid7()),
            )
        ).fetchall()
        p2 = "\n".join(str(r[0]) for r in p2_rows)
        assert "idx_doc_links_tenant_child" in p2, f"Missing child_doc_id index scan:\n{p2}"

        p3_rows = await (
            await conn.execute(
                "EXPLAIN SELECT seq_id FROM stock_ledger WHERE tenant_id = %s AND document_id = %s",
                (tenant_id, uuid7()),
            )
        ).fetchall()
        p3 = "\n".join(str(r[0]) for r in p3_rows)
        assert "Index Scan" in p3, f"Missing stock_ledger doc index scan:\n{p3}"
        assert "document_id" in p3, f"Missing stock_ledger document_id condition:\n{p3}"

    # Verify (after_moment, after_seq_id) pagination on /api/v2/inventory/ledger
    slug = f"t22-{uuid7().hex[-8:]}"
    async with admin_pool.connection() as conn:
        row = await (
            await conn.execute(
                "INSERT INTO tenants (id, slug, name) VALUES (%s, %s, 'T22 Tenant') RETURNING id",
                (uuid7(), slug),
            )
        ).fetchone()
        assert row is not None
        t_id = row[0]

    try:
        token = issue_scoped_token(tenant_id=t_id, scopes=("*",))
        app = create_app()
        app.state.db_pool = app_pool
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            r_wh = await client.post(
                "/api/v2/catalog/warehouses", headers=headers, json={"name": "WH1"}
            )
            assert r_wh.status_code == 201
            wh_id = r_wh.json()["id"]
            r_sku = await client.post(
                "/api/v2/catalog/assortment", headers=headers, json={"name": "SKU1"}
            )
            assert r_sku.status_code == 201
            sku_id = r_sku.json()["id"]
            async with app_pool.connection() as conn, conn.transaction():
                await conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(t_id),))
                org_id = uuid7()
                await conn.execute(
                    "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, 'Org')",
                    (org_id, t_id),
                )
            for idx in range(2):
                r_doc = await client.post(
                    "/api/v2/documents",
                    headers=headers,
                    json={
                        "doc_type": "supply",
                        "doc_number": f"S-{idx}",
                        "moment": f"2026-06-0{idx + 1}T10:00:00Z",
                        "organization_id": str(org_id),
                        "warehouse_id": wh_id,
                        "applicable": True,
                        "positions": [
                            {"assortment_id": sku_id, "quantity": "1", "price_minor": 1000}
                        ],
                    },
                )
                assert r_doc.status_code == 201, r_doc.text

            page1 = await client.get(
                "/api/v2/inventory/ledger", headers=headers, params={"limit": 1}
            )
            assert page1.status_code == 200
            d1 = page1.json()
            assert len(d1["items"]) == 1
            assert d1["next_cursor"] is not None
            assert d1["next_cursor_moment"] is not None

            page2 = await client.get(
                "/api/v2/inventory/ledger",
                headers=headers,
                params={
                    "limit": 1,
                    "after_moment": d1["next_cursor_moment"],
                    "after_seq_id": d1["next_cursor"],
                },
            )
            assert page2.status_code == 200
            d2 = page2.json()
            assert len(d2["items"]) == 1
            assert d2["items"][0]["seq_id"] != d1["items"][0]["seq_id"]
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            from psycopg import sql as pg_sql

            for tbl in (
                "fifo_cost_layers",
                "stock_ledger",
                "stock_balances",
                "document_lines",
                "documents",
                "assortment",
                "warehouses",
                "organizations",
            ):
                await conn.execute(
                    pg_sql.SQL("DELETE FROM {} WHERE tenant_id = %s").format(
                        pg_sql.Identifier(tbl)
                    ),
                    (t_id,),
                )
            await conn.execute("DELETE FROM tenants WHERE id = %s", (t_id,))
