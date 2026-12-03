"""Integration tests for P2-05: RBAC/ABAC, cost masking, closed periods, /trash, /audit, /async."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import create_db_pool, tenant_tx
from bormosklad.core.errors import ClosedPeriodError, PermissionDeniedError
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import OrganizationCreate, WarehouseCreate
from bormosklad.modules.catalog.service import create_organization, create_warehouse
from bormosklad.modules.docs.schemas import DocumentCreate
from bormosklad.modules.iam.rbac import (
    EmployeeCreate,
    RoleCreate,
    check_employee_abac,
    create_async_task,
    create_employee,
    create_role,
    set_closed_period,
)
from bormosklad.modules.iam.schemas import DepartmentCreate, TenantCreate
from bormosklad.modules.iam.service import create_department, create_tenant
from bormosklad.services.posting import create_document
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_rbac_abac_closed_periods_trash_audit_and_async(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    app = create_app()
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    async with pool:
        app.state.db_pool = pool
        tenant = await create_tenant(
            pool, TenantCreate(slug=f"rbac-{uuid7().hex[:8]}", name="RBAC Tenant")
        )
        try:
            dept1 = await create_department(pool, tenant.id, DepartmentCreate(name="Dept 1"))
            dept2 = await create_department(pool, tenant.id, DepartmentCreate(name="Dept 2"))
            wh1 = await create_warehouse(pool, tenant.id, WarehouseCreate(name="WH 1"))
            wh2 = await create_warehouse(pool, tenant.id, WarehouseCreate(name="WH 2"))
            org = await create_organization(pool, tenant.id, OrganizationCreate(name="Org RBAC"))

            role = await create_role(
                pool, tenant.id, RoleCreate(name="Cashier", can_view_cost=False)
            )
            emp = await create_employee(
                pool,
                tenant.id,
                EmployeeCreate(
                    name="Ivan",
                    login="ivan",
                    role_id=role.id,
                    department_id=dept1.id,
                    allowed_warehouse_ids=[wh1.id],
                    can_view_cost=False,
                ),
            )
            async with tenant_tx(pool, tenant.id) as conn:
                await check_employee_abac(
                    conn, tenant_id=tenant.id, employee_id=emp.id, warehouse_id=wh1.id
                )
                with pytest.raises(PermissionDeniedError):
                    await check_employee_abac(
                        conn, tenant_id=tenant.id, employee_id=emp.id, warehouse_id=wh2.id
                    )
                with pytest.raises(PermissionDeniedError):
                    await check_employee_abac(
                        conn,
                        tenant_id=tenant.id,
                        employee_id=emp.id,
                        entity_department_id=dept2.id,
                        shared=False,
                    )

            # Closed period check
            cutoff = datetime(2026, 1, 31, 23, 59, tzinfo=UTC)
            await set_closed_period(pool, tenant.id, "demand", cutoff)
            with pytest.raises(ClosedPeriodError):
                await create_document(
                    pool,
                    tenant.id,
                    DocumentCreate(
                        doc_type="demand",
                        doc_number="CLOSED-1",
                        moment=cutoff - timedelta(days=1),
                        organization_id=org.id,
                    ),
                )

            # /trash, /restore, /audit, /async, /context/*
            doc = await create_document(
                pool,
                tenant.id,
                DocumentCreate(
                    doc_type="demand",
                    doc_number="OPEN-1",
                    moment=cutoff + timedelta(days=5),
                    organization_id=org.id,
                ),
            )
            task = await create_async_task(pool, tenant.id, "export_stock")
            token = issue_scoped_token(tenant_id=tenant.id, actor_id=emp.id, can_view_cost=False)
            headers = {"Authorization": f"Bearer {token}"}

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                r_trash = await c.post(
                    f"/api/remap/1.2/entity/demand/{doc.id}/trash", headers=headers
                )
                assert r_trash.status_code == 200

                r_restore = await c.post(
                    f"/api/remap/1.2/entity/demand/{doc.id}/restore", headers=headers
                )
                assert r_restore.status_code == 200

                r_audit = await c.get("/api/remap/1.2/audit", headers=headers)
                assert r_audit.status_code == 200
                assert len(r_audit.json()["rows"]) >= 2

                r_async = await c.get(f"/api/remap/1.2/async/{task.id}", headers=headers)
                assert r_async.status_code == 200
                assert r_async.json()["status"] == "DONE"

                r_emp = await c.get("/api/remap/1.2/context/employee", headers=headers)
                assert r_emp.status_code == 200
                assert r_emp.json()["canViewCost"] is False

                r_comp = await c.get("/api/remap/1.2/context/companysettings", headers=headers)
                assert r_comp.status_code == 200
                assert r_comp.json()["name"] == "RBAC Tenant"
        finally:
            async with admin_pool.connection() as conn, conn.transaction():
                await conn.execute("DELETE FROM async_tasks WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM audit_events WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM employees WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM roles WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM departments WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
