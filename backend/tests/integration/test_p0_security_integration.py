"""Integration tests for PHASE P0 security requirements against PostgreSQL 18."""

from __future__ import annotations

import base64
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.config import get_settings
from bormosklad.core.db import create_db_pool
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    OrganizationCreate,
    WarehouseCreate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_organization,
    create_warehouse,
)
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.rbac import EmployeeCreate, create_employee
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.services.posting import create_document
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_p0_security_end_to_end(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    app = create_app()
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    slug = f"p0sec-{uuid7().hex[-10:]}"
    tenant_id = None

    async with pool:
        app.state.db_pool = pool
        tenant = await create_tenant(pool, TenantCreate(slug=slug, name="P0 Security Tenant"))
        tenant_id = tenant.id

        try:
            org = await create_organization(pool, tenant_id, OrganizationCreate(name="P0 Org"))
            wh1 = await create_warehouse(pool, tenant_id, WarehouseCreate(name="WH Allowed"))
            wh2 = await create_warehouse(pool, tenant_id, WarehouseCreate(name="WH Forbidden"))
            sku = await create_assortment(
                pool,
                tenant_id,
                AssortmentCreate(
                    name="Secret Cost SKU",
                    code=f"P0-{uuid7().hex[-6:]}",
                    buy_price_minor=MinorMoney(1234500),
                ),
            )
            await create_document(
                pool,
                tenant_id,
                DocumentCreate(
                    doc_type="supply",
                    doc_number="SUP-P0-1",
                    organization_id=org.id,
                    warehouse_id=wh1.id,
                    applicable=True,
                    positions=[
                        DocumentLineCreate(
                            assortment_id=sku.id,
                            quantity=Qty(Decimal("2")),
                            price_minor=MinorMoney(1234500),
                        )
                    ],
                ),
            )

            emp = await create_employee(
                pool,
                tenant_id,
                EmployeeCreate(
                    name="Restricted Cashier",
                    login="cashier",
                    allowed_warehouse_ids=[wh1.id],
                    can_view_cost=False,
                    password="correct-password",
                ),
            )

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                # P0-01: X-Tenant-Id without Bearer -> 401
                r_bypass = await client.get(
                    "/api/v2/catalog/warehouses",
                    headers={"X-Tenant-Id": str(tenant_id)},
                )
                assert r_bypass.status_code == 401

                # P0-02: Basic Auth wrong password -> 401; right password -> 200
                bad_basic = base64.b64encode(f"cashier@{slug}:wrong-password".encode()).decode()
                r_bad = await client.post(
                    "/api/remap/1.2/security/token",
                    headers={"Authorization": f"Basic {bad_basic}"},
                )
                assert r_bad.status_code == 401

                good_basic = base64.b64encode(f"cashier@{slug}:correct-password".encode()).decode()
                r_tok1 = await client.post(
                    "/api/remap/1.2/security/token?strict_revoke=true",
                    headers={"Authorization": f"Basic {good_basic}"},
                )
                assert r_tok1.status_code == 200
                tok1 = r_tok1.json()["access_token"]

                # P0-03: strict_revoke=true revokes tok1 in PostgreSQL
                r_tok2 = await client.post(
                    "/api/remap/1.2/security/token?strict_revoke=true",
                    headers={"Authorization": f"Basic {good_basic}"},
                )
                assert r_tok2.status_code == 200
                tok2 = r_tok2.json()["access_token"]
                assert tok1 != tok2

                r_revoked = await client.get(
                    "/api/remap/1.2/entity/store",
                    headers={"Authorization": f"Bearer {tok1}"},
                )
                assert r_revoked.status_code == 401

                r_active = await client.get(
                    "/api/remap/1.2/entity/store",
                    headers={"Authorization": f"Bearer {tok2}"},
                )
                assert r_active.status_code == 200

                # P0-02: anonymous /api/v2/iam/tokens -> 401; admin key -> 200
                r_anon_tok = await client.post(
                    "/api/v2/iam/tokens",
                    json={"tenant_id": str(tenant_id)},
                )
                assert r_anon_tok.status_code == 401

                r_adm_tok = await client.post(
                    "/api/v2/iam/tokens",
                    json={"tenant_id": str(tenant_id), "can_view_cost": True},
                    headers={"X-Admin-Key": get_settings().admin_api_key},
                )
                assert r_adm_tok.status_code == 200

                # P0-04: can_view_cost=False masking & ABAC warehouse restriction
                restricted_tok = issue_scoped_token(
                    tenant_id=tenant_id,
                    actor_id=emp.id,
                    can_view_cost=False,
                    scopes=("*",),
                )
                r_headers = {"Authorization": f"Bearer {restricted_tok}"}

                assort_r = await client.get("/api/v2/catalog/assortment", headers=r_headers)
                assert assort_r.status_code == 200
                for item in assort_r.json()["items"]:
                    assert "buy_price_minor" not in item

                docs_r = await client.get("/api/v2/documents", headers=r_headers)
                assert docs_r.status_code == 200
                doc_id = docs_r.json()["items"][0]["id"]
                doc_detail = await client.get(f"/api/v2/documents/{doc_id}", headers=r_headers)
                assert doc_detail.status_code == 200
                for pos in doc_detail.json()["positions"]:
                    assert "computed_cost_minor" not in pos

                bal_r = await client.get("/api/v2/inventory/balances", headers=r_headers)
                assert bal_r.status_code == 200
                for b in bal_r.json():
                    assert "total_cost_minor" not in b

                led_r = await client.get("/api/v2/inventory/ledger", headers=r_headers)
                assert led_r.status_code == 200
                for entry in led_r.json()["items"]:
                    assert "computed_cost_minor" not in entry
                    assert "inward_unit_cost_minor" not in entry

                # ABAC forbidden warehouse -> 403
                forbidden_bal = await client.get(
                    f"/api/v2/inventory/balances?warehouse_id={wh2.id}",
                    headers=r_headers,
                )
                assert forbidden_bal.status_code == 403
        finally:
            async with admin_pool.connection() as conn, conn.transaction():
                await conn.execute(
                    "DELETE FROM active_remap_tokens WHERE tenant_id = %s", (tenant_id,)
                )
                await conn.execute("DELETE FROM revoked_tokens WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant_id,))
                await conn.execute(
                    "DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant_id,)
                )
                await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant_id,))
                await conn.execute(
                    "DELETE FROM stock_sync_state WHERE tenant_id = %s", (tenant_id,)
                )
                await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM employees WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))
