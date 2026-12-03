"""Integration tests for P1-02 (9 document types, overhead, bundles) & P1-03 (3-plane reserves)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import InsufficientStockError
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
    set_bundle_components,
)
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate, DocumentUpdate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.services.posting import create_document, update_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_document_lifecycle_overhead_bundles_move_and_reserves(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-docs-{uuid7().hex[:8]}", name="Docs Tenant"),
    )
    try:
        wh1 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="Main"))
        wh2 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="Branch"))
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org 1"))
        sku = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Item A"))
        bundle = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(kind="bundle", name="Kit A")
        )
        await set_bundle_components(
            app_pool,
            tenant.id,
            bundle.id,
            [BundleComponentInput(component_id=sku.id, quantity=Qty(Decimal("2")))],
        )

        t0 = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)

        # 1. Supply 10 units @ 100 RUB + 100 RUB overhead -> unit=110 RUB, sum=1000 RUB
        sync_id = uuid7()
        supply_payload = DocumentCreate(
            doc_type="supply",
            doc_number="SUP-1",
            moment=t0,
            applicable=True,
            organization_id=org.id,
            warehouse_id=wh1.id,
            overhead_minor=MinorMoney(100_0000),
            sync_id=sync_id,
            positions=[
                DocumentLineCreate(
                    assortment_id=sku.id,
                    quantity=Qty(Decimal("10")),
                    price_minor=MinorMoney(100_0000),
                )
            ],
        )
        sup = await create_document(app_pool, tenant.id, supply_payload)
        assert sup.applicable is True
        assert sup.sum_minor == 1000_0000
        assert sup.positions[0].allocated_overhead_minor == 100_0000
        assert sup.positions[0].computed_cost_minor == 1100_0000

        # Idempotent syncId check
        sup_dup = await create_document(app_pool, tenant.id, supply_payload)
        assert sup_dup.id == sup.id

        # 2. PurchaseOrder for 5 units -> intransit_qty = 5, available_qty = 15
        po = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="purchaseorder",
                doc_number="PO-1",
                moment=t0 + timedelta(minutes=1),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                positions=[DocumentLineCreate(assortment_id=sku.id, quantity=Qty(Decimal("5")))],
            ),
        )

        # 3. CustomerOrder reserving 4 units -> reserve_qty = 4, available_qty = 10 + 5 - 4 = 11
        co = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="customerorder",
                doc_number="CO-1",
                moment=t0 + timedelta(minutes=2),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                reserve_mode="ALL",
                positions=[DocumentLineCreate(assortment_id=sku.id, quantity=Qty(Decimal("4")))],
            ),
        )

        async with tenant_tx(app_pool, tenant.id) as conn:
            cur = await conn.execute(
                """
                SELECT stock_qty, reserve_qty, intransit_qty, available_qty
                FROM stock_balances
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                """,
                (tenant.id, wh1.id, sku.id),
            )
            row = await cur.fetchone()
            assert row == (
                Decimal("10.000000"),
                Decimal("4.000000"),
                Decimal("5.000000"),
                Decimal("11.000000"),
            )

        # 4. Unlinked demand for 8 units with block_reserved_shipment=True -> unreserved=6 < 8
        with pytest.raises(InsufficientStockError):
            await create_document(
                app_pool,
                tenant.id,
                DocumentCreate(
                    doc_type="demand",
                    doc_number="DEM-FAIL",
                    moment=t0 + timedelta(minutes=3),
                    applicable=True,
                    organization_id=org.id,
                    warehouse_id=wh1.id,
                    positions=[
                        DocumentLineCreate(assortment_id=sku.id, quantity=Qty(Decimal("8")))
                    ],
                ),
                block_reserved_shipment=True,
            )

        # 5. Linked demand to CustomerOrder (2 kits = 4 units of sku) -> releases reserve_qty!
        dem = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-1",
                moment=t0 + timedelta(minutes=4),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                linked_parent_doc_ids=[co.id],
                positions=[
                    DocumentLineCreate(
                        assortment_id=bundle.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(300_0000),
                    )
                ],
            ),
        )
        assert dem.positions[0].computed_cost_minor == 440_0000  # 4 * 110 RUB

        # 6. Move 2 units from wh1 -> wh2
        mv = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="move",
                doc_number="MV-1",
                moment=t0 + timedelta(minutes=5),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                target_wh_id=wh2.id,
                positions=[DocumentLineCreate(assortment_id=sku.id, quantity=Qty(Decimal("2")))],
            ),
        )
        assert mv.applicable is True

        # 7. Linked supply to PurchaseOrder -> releases intransit_qty
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-2",
                moment=t0 + timedelta(minutes=6),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                linked_parent_doc_ids=[po.id],
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("5")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )

        # 8. Unpost & edit demand -> revision bumped to 2
        dem_upd = await update_document(
            app_pool,
            tenant.id,
            dem.id,
            DocumentUpdate(applicable=False),
        )
        assert dem_upd is not None
        assert dem_upd.applicable is False
        assert dem_upd.revision == 2
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM procrastinate_jobs WHERE args->>'tenant_id' = %s",
                (str(tenant.id),),
            )
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_links WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM bundle_components WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
