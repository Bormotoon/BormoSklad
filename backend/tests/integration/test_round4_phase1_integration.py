"""Integration tests for TODO4 Phase 1 (R4-01..R4-05) against PostgreSQL 18."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx
import psycopg
import pytest

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import PermissionDeniedError
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, WarehouseCreate
from bormosklad.modules.catalog.service import create_assortment, create_warehouse
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.rbac import (
    EmployeeCreate,
    RoleCreate,
    authenticate_employee_by_login,
    check_employee_abac,
    create_employee,
    create_role,
)
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.integrations.marketplaces.state_table import create_marketplace_channel
from bormosklad.modules.integrations.vendor_api import issue_vendor_jwt
from bormosklad.services.posting import create_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_r4_01_partition_rls_and_tenants_least_privilege(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"r4-01-{uuid7().hex[:8]}", name="R4-01 Tenant"),
    )
    try:
        async with app_pool.connection() as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await conn.execute("SELECT 1 FROM stock_ledger_default LIMIT 1")
            await conn.rollback()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await conn.execute("SELECT 1 FROM audit_events_default LIMIT 1")
            await conn.rollback()
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await conn.execute(
                    "INSERT INTO tenants (id, slug, name) VALUES (%s, %s, %s)",
                    (uuid7(), "evil", "Evil"),
                )
            await conn.rollback()
        async with tenant_tx(app_pool, tenant.id) as conn:
            cur = await conn.execute("SELECT count(*) FROM stock_ledger")
            row = await cur.fetchone()
            assert row is not None
            assert row[0] == 0
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))


@pytest.mark.integration
async def test_r4_02_r4_03_r4_04_rbac_abac_mcp_vendor_and_creds(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"r4-sec-{uuid7().hex[:8]}", name="R4 Sec Tenant"),
    )
    try:
        wh1 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH-1"))
        await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH-2"))
        sku = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(name="SKU-1", buy_price_minor=MinorMoney(100_0000)),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            org_id = uuid7()
            dept_a = uuid7()
            await conn.execute(
                "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
                (org_id, tenant.id, "Org 1"),
            )
            await conn.execute(
                "INSERT INTO departments (id, tenant_id, name) VALUES (%s, %s, %s)",
                (dept_a, tenant.id, "Dept A"),
            )

        # Employee with no role -> scopes=()
        emp_norole = await create_employee(
            app_pool,
            tenant.id,
            EmployeeCreate(name="NoRole", login="norole", password="password1"),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            _, _, scopes_nr = await authenticate_employee_by_login(
                conn, tenant_id=tenant.id, login="norole", password="password1"
            )
            assert scopes_nr == ()

        role_ro = await create_role(
            app_pool,
            tenant.id,
            RoleCreate(
                name="ReadDocs",
                can_view_cost=False,
                permissions={"scopes": ["docs:read", "iam:tokens:issue", "catalog:write"]},
            ),
        )
        emp_nodept = await create_employee(
            app_pool,
            tenant.id,
            EmployeeCreate(
                name="NoDept",
                login="nodept",
                password="password2",
                role_id=role_ro.id,
                department_id=None,
                allowed_warehouse_ids=[wh1.id],
                can_view_cost=False,
            ),
        )

        # Private doc in Dept A must be denied to employee with department_id=None
        priv_doc = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="PRIV-1",
                organization_id=org_id,
                warehouse_id=wh1.id,
                department_id=dept_a,
                shared=False,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(200_0000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            with pytest.raises(PermissionDeniedError):
                await check_employee_abac(
                    conn,
                    tenant_id=tenant.id,
                    employee_id=emp_nodept.id,
                    warehouse_id=wh1.id,
                    entity_department_id=dept_a,
                    shared=False,
                )

        # Encrypted marketplace credentials stored in DB
        ch = await create_marketplace_channel(
            app_pool,
            tenant.id,
            provider="ozon",
            name="Ozon",
            warehouse_id=wh1.id,
            credentials_json={"client_id": "c1", "api_key": "super-secret-ozon-key"},
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            cur = await conn.execute(
                "SELECT credentials_json::text FROM marketplace_channels WHERE id = %s",
                (ch.id,),
            )
            raw_json = await cur.fetchone()
            assert raw_json is not None
            assert "_encrypted" in raw_json[0]
            assert "super-secret-ozon-key" not in raw_json[0]

        app = create_app()
        app.state.db_pool = app_pool
        tok_nodept = issue_scoped_token(
            tenant_id=tenant.id,
            actor_id=emp_nodept.id,
            can_view_cost=False,
            scopes=("docs:read", "iam:tokens:issue", "catalog:write"),
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # R4-02: cannot issue token with actor_id=None or another actor
            r_imp = await client.post(
                "/api/v2/iam/tokens",
                headers={"Authorization": f"Bearer {tok_nodept}"},
                json={"tenant_id": str(tenant.id), "actor_id": None},
            )
            # actor_id=None in request is forced to caller_auth.actor_id, another actor -> 403
            assert r_imp.status_code == 200
            issued_ctx = r_imp.json()["access_token"]
            from bormosklad.api.auth import verify_scoped_token

            assert verify_scoped_token(issued_ctx).actor_id == emp_nodept.id
            r_imp2 = await client.post(
                "/api/v2/iam/tokens",
                headers={"Authorization": f"Bearer {tok_nodept}"},
                json={"tenant_id": str(tenant.id), "actor_id": str(emp_norole.id)},
            )
            assert r_imp2.status_code == 403

            # R4-03: private doc hidden from list & 403 on buy_price_minor mutation
            r_docs = await client.get(
                "/api/v2/documents",
                headers={"Authorization": f"Bearer {tok_nodept}"},
            )
            assert r_docs.status_code == 200
            assert all(d["id"] != str(priv_doc.id) for d in r_docs.json()["items"])

            r_buy = await client.post(
                "/api/v2/catalog/assortment",
                headers={"Authorization": f"Bearer {tok_nodept}"},
                json={"name": "Hack", "buy_price_minor": 999},
            )
            assert r_buy.status_code == 403

            # R4-04: /audit and /entity/webhook require scopes; expand masks without catalog:read
            r_audit = await client.get(
                "/api/remap/1.2/audit",
                headers={"Authorization": f"Bearer {tok_nodept}"},
            )
            assert r_audit.status_code == 403
            r_wh = await client.get(
                "/api/remap/1.2/entity/webhook",
                headers={"Authorization": f"Bearer {tok_nodept}"},
            )
            assert r_wh.status_code == 403

            # R4-04: Vendor install + deactivate revokes token
            vjwt1 = issue_vendor_jwt(app_uid="app.r4", tenant_id=tenant.id, jti=str(uuid4()))
            r_v1 = await client.put(
                "/api/vendor/1.0/apps/app.r4",
                headers={"Authorization": f"Bearer {vjwt1}"},
                json={"app_uid": "app.r4", "name": "R4 App", "tenant_id": str(tenant.id)},
            )
            assert r_v1.status_code == 200
            v_tok = r_v1.json()["access_token"]

            vjwt2 = issue_vendor_jwt(app_uid="app.r4", tenant_id=tenant.id, jti=str(uuid4()))
            r_vdel = await client.delete(
                "/api/vendor/1.0/apps/app.r4",
                headers={"Authorization": f"Bearer {vjwt2}"},
            )
            assert r_vdel.status_code == 200

            r_revoked = await client.get(
                "/api/v2/catalog/assortment",
                headers={"Authorization": f"Bearer {v_tok}"},
            )
            assert r_revoked.status_code == 401
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM vendor_apps WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM revoked_tokens WHERE tenant_id = %s", (tenant.id,))
            await conn.execute(
                "DELETE FROM marketplace_channels WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM employees WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM roles WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM departments WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
