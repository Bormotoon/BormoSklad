"""Integration tests for IAM (tenants, departments) and Catalog (warehouses, assortment)."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    AssortmentUpdate,
    WarehouseCreate,
    WarehouseUpdate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_warehouse,
    get_assortment,
    list_assortment,
    list_warehouses,
    update_assortment,
    update_warehouse,
)
from bormosklad.modules.iam.schemas import DepartmentCreate, TenantCreate
from bormosklad.modules.iam.service import (
    create_department,
    create_tenant,
    get_department,
    get_tenant,
    list_departments,
)

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_iam_tenant_and_department_crud(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    slug_a = f"test-iam-a-{uuid7().hex[:8]}"
    slug_b = f"test-iam-b-{uuid7().hex[:8]}"
    tenant_a = await create_tenant(app_pool, TenantCreate(slug=slug_a, name="Tenant A"))
    tenant_b = await create_tenant(app_pool, TenantCreate(slug=slug_b, name="Tenant B"))

    try:
        fetched = await get_tenant(app_pool, tenant_a.id)
        assert fetched is not None
        assert fetched.slug == slug_a

        dept_a = await create_department(
            app_pool,
            tenant_a.id,
            DepartmentCreate(name="Sales Dept", external_code="SALES"),
        )
        assert dept_a.tenant_id == tenant_a.id
        assert dept_a.name == "Sales Dept"

        # Tenant B cannot see Tenant A's department under FORCE RLS
        assert await get_department(app_pool, tenant_b.id, dept_a.id) is None
        assert await list_departments(app_pool, tenant_b.id) == []
        assert len(await list_departments(app_pool, tenant_a.id)) == 1
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM departments WHERE tenant_id = ANY(%s)",
                ([tenant_a.id, tenant_b.id],),
            )
            await conn.execute(
                "DELETE FROM tenants WHERE id = ANY(%s)",
                ([tenant_a.id, tenant_b.id],),
            )


@pytest.mark.integration
async def test_catalog_warehouses_and_assortment_crud(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    slug = f"test-cat-{uuid7().hex[:8]}"
    tenant = await create_tenant(app_pool, TenantCreate(slug=slug, name="Catalog Tenant"))

    try:
        wh = await create_warehouse(
            app_pool,
            tenant.id,
            WarehouseCreate(name="Main WH", code="WH-01", address_storage=True),
        )
        assert wh.address_storage is True
        assert wh.code == "WH-01"

        # Update with omitted code (keep) vs explicit null (clear)
        wh_updated = await update_warehouse(
            app_pool,
            tenant.id,
            wh.id,
            WarehouseUpdate(name="Main WH Renamed"),
        )
        assert wh_updated is not None
        assert wh_updated.name == "Main WH Renamed"
        assert wh_updated.code == "WH-01"

        wh_cleared = await update_warehouse(
            app_pool,
            tenant.id,
            wh.id,
            WarehouseUpdate(code=None),
        )
        assert wh_cleared is not None
        assert wh_cleared.code is None
        assert len(await list_warehouses(app_pool, tenant.id)) == 1

        # Assortment CRUD + sync_id idempotency across kinds
        sync_id = uuid7()
        prod1 = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(
                kind="product",
                name="Widget X",
                code="WX-1",
                buy_price_minor=MinorMoney(150_0000),
                sync_id=sync_id,
            ),
        )
        prod1_dup = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(
                kind="product",
                name="Widget X Duplicate",
                sync_id=sync_id,
            ),
        )
        assert prod1_dup.id == prod1.id
        assert prod1_dup.name == "Widget X"

        for kind in ("variant", "service", "bundle", "consignment"):
            item = await create_assortment(
                app_pool,
                tenant.id,
                AssortmentCreate(kind=kind, name=f"Item {kind}"),
            )
            assert item.kind == kind

        items = await list_assortment(app_pool, tenant.id)
        assert len(items) == 5

        updated = await update_assortment(
            app_pool,
            tenant.id,
            prod1.id,
            AssortmentUpdate(article="ART-99"),
        )
        assert updated is not None
        assert updated.article == "ART-99"
        assert updated.code == "WX-1"
        fetched_prod = await get_assortment(app_pool, tenant.id, prod1.id)
        assert fetched_prod is not None
        assert fetched_prod.article == "ART-99"
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
