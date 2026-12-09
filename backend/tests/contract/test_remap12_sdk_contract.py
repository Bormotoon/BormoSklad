"""Remap 1.2 SDK contract test suite against FastAPI + PostgreSQL 18."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

import httpx
import pytest

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import WarehouseCreate
from bormosklad.modules.catalog.service import create_warehouse
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.services.posting import create_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.contract
@pytest.mark.integration
async def test_r4_24_remap12_full_sdk_contract(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="Contract Corp", slug=f"ct-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id
    wh = await create_warehouse(app_pool, t_id, WarehouseCreate(name="Main WH"))
    async with tenant_tx(app_pool, t_id) as conn:
        org_id = uuid7()
        cp_id = uuid7()
        await conn.execute(
            "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
            (org_id, t_id, "Org Contract"),
        )
        await conn.execute(
            "INSERT INTO counterparties (id, tenant_id, name) VALUES (%s, %s, %s)",
            (cp_id, t_id, "Buyer LLC"),
        )

    app = create_app()
    app.state.db_pool = app_pool
    admin_tok = issue_scoped_token(tenant_id=t_id, scopes=("*",))
    nocost_tok = issue_scoped_token(tenant_id=t_id, can_view_cost=False, scopes=("*",))
    headers = {"Authorization": f"Bearer {admin_tok}", "Accept-Encoding": "gzip"}
    nocost_headers = {"Authorization": f"Bearer {nocost_tok}", "Accept-Encoding": "gzip"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # 1. Create product idempotently via syncId
        sync_prod = str(uuid7())
        r_p1 = await client.post(
            "/api/remap/1.2/entity/product",
            headers=headers,
            json={
                "name": "Contract Coffee",
                "code": "CC-01",
                "syncId": sync_prod,
                "buyPrice": {"value": 10000},
                "salePrices": [{"value": 25000}],
            },
        )
        assert r_p1.status_code in (200, 201)
        prod_id = r_p1.json()["id"]

        r_p2 = await client.post(
            "/api/remap/1.2/entity/product",
            headers=headers,
            json={"name": "Contract Coffee", "code": "CC-01", "syncId": sync_prod},
        )
        assert r_p2.status_code in (200, 201)
        assert r_p2.json()["id"] == prod_id

        # 2. PUT omitted vs explicit null
        r_put = await client.put(
            f"/api/remap/1.2/entity/product/{prod_id}",
            headers=headers,
            json={"code": None},
        )
        assert r_put.status_code == 200
        assert r_put.json()["name"] == "Contract Coffee"
        assert r_put.json()["code"] is None

        # 3. Filter query
        r_flt = await client.get(
            "/api/remap/1.2/entity/product",
            params={"filter": "name=Contract Coffee"},
            headers=headers,
        )
        assert r_flt.status_code == 200
        assert len(r_flt.json()["rows"]) == 1

        # 4. Seed stock via supply
        await create_document(
            app_pool,
            t_id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-CT",
                applicable=True,
                organization_id=org_id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=prod_id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )

        # 5. Customerorder + demand + expand + can_view_cost=False masking
        def _meta(et: str, eid: object) -> dict[str, object]:
            return {
                "meta": {
                    "href": f"http://testserver/api/remap/1.2/entity/{et}/{eid}",
                    "type": et,
                }
            }

        r_co = await client.post(
            "/api/remap/1.2/entity/customerorder",
            headers=headers,
            json={
                "name": "CO-CT-1",
                "applicable": True,
                "organization": _meta("organization", org_id),
                "agent": _meta("counterparty", cp_id),
                "store": _meta("store", wh.id),
                "positions": [
                    {
                        "quantity": 2,
                        "price": 25000,
                        "reserve": 2,
                        "assortment": _meta("product", prod_id),
                    }
                ],
            },
        )
        assert r_co.status_code in (200, 201)

        r_dem = await client.post(
            "/api/remap/1.2/entity/demand",
            headers=headers,
            json={
                "name": "DEM-CT-1",
                "applicable": True,
                "organization": _meta("organization", org_id),
                "agent": _meta("counterparty", cp_id),
                "store": _meta("store", wh.id),
                "positions": [
                    {
                        "quantity": 3,
                        "price": 25000,
                        "assortment": _meta("product", prod_id),
                    }
                ],
            },
        )
        assert r_dem.status_code in (200, 201)
        dem_id = r_dem.json()["id"]

        r_exp = await client.get(
            f"/api/remap/1.2/entity/demand/{dem_id}",
            params={"expand": "positions.assortment"},
            headers=nocost_headers,
        )
        assert r_exp.status_code == 200
        dem_body = r_exp.json()
        assert "cost" not in dem_body
        for row in dem_body.get("positions", {}).get("rows", []):
            assert "cost" not in row
            assert "buyPrice" not in row.get("assortment", {})

        # 6. Webhook registration + report/stock/all
        r_wh = await client.post(
            "/api/remap/1.2/entity/webhook",
            headers=headers,
            json={"entity_type": "demand", "action": "CREATE", "url": "https://example.com/hook"},
        )
        assert r_wh.status_code in (200, 201)

        r_stk = await client.get("/api/remap/1.2/report/stock/all", headers=nocost_headers)
        assert r_stk.status_code == 200
        assert len(r_stk.json()["rows"]) >= 1
        assert "price" not in r_stk.json()["rows"][0]

        # 7. R5-10: fields=stock on demand positions (with cost masking)
        r_dem_stk = await client.get(
            f"/api/remap/1.2/entity/demand/{dem_id}",
            params={"fields": "stock"},
            headers=headers,
        )
        assert r_dem_stk.status_code == 200
        pos_stock = r_dem_stk.json()["positions"]["rows"][0]["stock"]
        assert "quantity" in pos_stock
        assert "available" in pos_stock
        assert "cost" in pos_stock

        r_dem_stk_nc = await client.get(
            f"/api/remap/1.2/entity/demand/{dem_id}",
            params={"fields": "stock"},
            headers=nocost_headers,
        )
        assert r_dem_stk_nc.status_code == 200
        assert "cost" not in r_dem_stk_nc.json()["positions"]["rows"][0]["stock"]

        # 8. R5-10: entity/webhookstock enqueues delivery on stock change
        r_whs = await client.post(
            "/api/remap/1.2/entity/webhookstock",
            headers=headers,
            json={"entity_type": "product", "action": "UPDATE", "url": "https://example.com/stk"},
        )
        assert r_whs.status_code in (200, 201)
        assert r_whs.json()["entity_type"] == "webhookstock"

        await create_document(
            app_pool,
            t_id,
            DocumentCreate(
                doc_type="enter",
                doc_number="ENT-WHS-1",
                applicable=True,
                organization_id=org_id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=prod_id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(10000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, t_id) as conn:
            cur_deliv = await conn.execute(
                "SELECT count(*) FROM webhook_deliveries "
                "WHERE tenant_id = %s AND entity_type = 'webhookstock'",
                (t_id,),
            )
            deliv_row = await cur_deliv.fetchone()
            assert deliv_row is not None
            assert int(deliv_row[0]) >= 1

        # 9. R5-10: Commission contract deduction in profit report
        async with tenant_tx(app_pool, t_id) as conn:
            contract_id = uuid7()
            await conn.execute(
                """
                INSERT INTO contracts (
                    id, tenant_id, name, contract_type, organization_id, counterparty_id
                ) VALUES (%s, %s, %s, 'Commission', %s, %s)
                """,
                (contract_id, t_id, "Comm Contract", org_id, cp_id),
            )
        await create_document(
            app_pool,
            t_id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-COMM-1",
                applicable=True,
                organization_id=org_id,
                counterparty_id=cp_id,
                contract_id=contract_id,
                warehouse_id=wh.id,
                attributes_json={"commission_minor": 5000},
                positions=[
                    DocumentLineCreate(
                        assortment_id=prod_id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(25000),
                    )
                ],
            ),
        )
        r_prof = await client.get("/api/remap/1.2/report/profit/byproduct", headers=headers)
        assert r_prof.status_code == 200
        assert len(r_prof.json()["rows"]) >= 1


@pytest.mark.contract
@pytest.mark.integration
async def test_r6_02_webhookstock_respects_x_lognex_webhook_disable(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="WebhookDisable Corp", slug=f"whd-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id
    wh = await create_warehouse(app_pool, t_id, WarehouseCreate(name="Main WH"))
    async with tenant_tx(app_pool, t_id) as conn:
        org_id = uuid7()
        cp_id = uuid7()
        await conn.execute(
            "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
            (org_id, t_id, "Org WHD"),
        )
        await conn.execute(
            "INSERT INTO counterparties (id, tenant_id, name) VALUES (%s, %s, %s)",
            (cp_id, t_id, "Buyer WHD"),
        )

    app = create_app()
    app.state.db_pool = app_pool
    tok = issue_scoped_token(tenant_id=t_id, scopes=("*",))
    headers = {"Authorization": f"Bearer {tok}", "Accept-Encoding": "gzip"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        r_p = await client.post(
            "/api/remap/1.2/entity/product",
            headers=headers,
            json={"name": "WHD Coffee", "code": "WHD-01", "buyPrice": {"value": 10000}},
        )
        assert r_p.status_code in (200, 201)
        prod_id = r_p.json()["id"]

        await create_document(
            app_pool,
            t_id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-WHD-1",
                applicable=True,
                organization_id=org_id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=prod_id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )

        r_whs = await client.post(
            "/api/remap/1.2/entity/webhookstock",
            headers=headers,
            json={"entity_type": "product", "action": "UPDATE", "url": "https://example.com/stk"},
        )
        assert r_whs.status_code in (200, 201)

        demand_payload = {
            "name": "DEM-WHD-1",
            "applicable": True,
            "organization": {
                "meta": {"href": f"http://testserver/api/remap/1.2/entity/organization/{org_id}"}
            },
            "agent": {
                "meta": {"href": f"http://testserver/api/remap/1.2/entity/counterparty/{cp_id}"}
            },
            "store": {"meta": {"href": f"http://testserver/api/remap/1.2/entity/store/{wh.id}"}},
            "positions": [
                {
                    "assortment": {
                        "meta": {
                            "href": f"http://testserver/api/remap/1.2/entity/product/{prod_id}"
                        }
                    },
                    "quantity": 1,
                    "price": 25000,
                }
            ],
        }

        # With X-Lognex-WebHook-Disable: true -> 0 webhookstock deliveries
        r_d1 = await client.post(
            "/api/remap/1.2/entity/demand",
            headers={**headers, "X-Lognex-WebHook-Disable": "true"},
            json=demand_payload,
        )
        assert r_d1.status_code in (200, 201)
        async with tenant_tx(app_pool, t_id) as conn:
            cur0 = await conn.execute(
                "SELECT count(*) FROM webhook_deliveries "
                "WHERE tenant_id = %s AND entity_type = 'webhookstock'",
                (t_id,),
            )
            row0 = await cur0.fetchone()
            assert row0 is not None
            assert int(row0[0]) == 0

        # Without X-Lognex-WebHook-Disable -> webhookstock delivery enqueued
        demand_payload["name"] = "DEM-WHD-2"
        r_d2 = await client.post(
            "/api/remap/1.2/entity/demand",
            headers=headers,
            json=demand_payload,
        )
        assert r_d2.status_code in (200, 201)
        async with tenant_tx(app_pool, t_id) as conn:
            cur1 = await conn.execute(
                "SELECT count(*) FROM webhook_deliveries "
                "WHERE tenant_id = %s AND entity_type = 'webhookstock'",
                (t_id,),
            )
            row1 = await cur1.fetchone()
            assert row1 is not None
            assert int(row1[0]) >= 1
