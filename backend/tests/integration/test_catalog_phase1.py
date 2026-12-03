"""Integration tests for Phase 1 catalog entities, bundles, and barcode lookup."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    BundleComponentInput,
    ContractCreate,
    CounterpartyCreate,
    CounterpartyUpdate,
    OrganizationCreate,
    PriceTypeCreate,
    ProductFolderCreate,
    ProjectCreate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_contract,
    create_counterparty,
    create_organization,
    create_price_type,
    create_product_folder,
    create_project,
    find_assortment_by_barcode,
    get_bundle_components,
    list_product_folders,
    set_bundle_components,
    update_counterparty,
)
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_catalog_bundles_barcodes_and_counterparties(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-p1-cat-{uuid7().hex[:8]}", name="P1 Catalog"),
    )
    try:
        folder = await create_product_folder(
            app_pool, tenant.id, ProductFolderCreate(name="Electronics", code="EL")
        )
        assert len(await list_product_folders(app_pool, tenant.id)) == 1

        pt = await create_price_type(app_pool, tenant.id, PriceTypeCreate(name="Wholesale"))
        assert pt.name == "Wholesale"

        comp = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(
                kind="product",
                folder_id=folder.id,
                name="USB Cable",
                barcodes=[{"type": "EAN13", "value": "4600000000012"}],
            ),
        )
        serial_comp = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(kind="product", name="Phone", tracking_type="SERIAL"),
        )
        bundle = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(
                kind="bundle",
                name="Starter Kit",
                bundle_overhead_minor=MinorMoney(50_0000),
            ),
        )

        # Barcode search
        found_bc = await find_assortment_by_barcode(app_pool, tenant.id, "4600000000012")
        assert [x.id for x in found_bc] == [comp.id]

        # Bundle forbids SERIAL components
        with pytest.raises(BormoSkladError):
            await set_bundle_components(
                app_pool,
                tenant.id,
                bundle.id,
                [BundleComponentInput(component_id=serial_comp.id, quantity=Qty(Decimal("1")))],
            )

        # Valid bundle component
        comps = await set_bundle_components(
            app_pool,
            tenant.id,
            bundle.id,
            [BundleComponentInput(component_id=comp.id, quantity=Qty(Decimal("2")))],
        )
        assert len(comps) == 1
        assert len(await get_bundle_components(app_pool, tenant.id, bundle.id)) == 1

        # Counterparty, Organization, Contract, Project
        org = await create_organization(
            app_pool,
            tenant.id,
            OrganizationCreate(name="OOO Romashka", inn="7700000001"),
        )
        cp = await create_counterparty(
            app_pool,
            tenant.id,
            CounterpartyCreate(name="OOO Buyer", inn="7700000002", phone="+79990000000"),
        )
        cp_upd = await update_counterparty(
            app_pool,
            tenant.id,
            cp.id,
            CounterpartyUpdate(phone=None),
        )
        assert cp_upd is not None
        assert cp_upd.phone is None
        assert cp_upd.inn == "7700000002"

        contract = await create_contract(
            app_pool,
            tenant.id,
            ContractCreate(name="Contract #1", organization_id=org.id, counterparty_id=cp.id),
        )
        assert contract.organization_id == org.id

        proj = await create_project(app_pool, tenant.id, ProjectCreate(name="Q1 Launch"))
        assert proj.name == "Q1 Launch"
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM bundle_components WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM product_folders WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM price_types WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM contracts WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM counterparties WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM projects WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
