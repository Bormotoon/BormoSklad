"""Integration tests for TODO4 Phase 2 (R4-06..R4-09) against PostgreSQL 18."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

import httpx
import pytest
from psycopg import sql

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError, InsufficientStockError
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.attributes import (
    AttributeDefinitionCreate,
    create_attribute_definition,
    sync_entity_attributes,
)
from bormosklad.modules.catalog.repository import set_bundle_components
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    BundleComponentInput,
    WarehouseCreate,
)
from bormosklad.modules.catalog.service import create_assortment, create_warehouse
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate, DocumentUpdate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.services.posting import create_document, update_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_r4_06_r4_07_r4_08_r4_09_accounting_integrity(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"r4-p2-{uuid7().hex[:8]}", name="R4 P2 Tenant"),
    )
    try:
        wh1 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH-1"))
        wh2 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="WH-2"))
        sku1 = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="SKU-1"))
        sku2 = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="SKU-2"))
        sku3 = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="SKU-3"))
        bnd = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(kind="bundle", name="Bundle-3")
        )
        serial_sku = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(name="Serial-SKU", tracking_type="SERIAL"),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            org_id = uuid7()
            await conn.execute(
                "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
                (org_id, tenant.id, "Org P2"),
            )
            await set_bundle_components(
                conn,
                tenant.id,
                bnd.id,
                [
                    BundleComponentInput(component_id=sku1.id, quantity=Qty(Decimal("1"))),
                    BundleComponentInput(component_id=sku2.id, quantity=Qty(Decimal("1"))),
                    BundleComponentInput(component_id=sku3.id, quantity=Qty(Decimal("1"))),
                ],
            )

        # R4-07: Exact conservation on supply (qty=3, price=333333, overhead=100)
        sup = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-EXACT",
                applicable=True,
                organization_id=org_id,
                warehouse_id=wh1.id,
                overhead_minor=MinorMoney(100),
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku1.id,
                        quantity=Qty(Decimal("3")),
                        price_minor=MinorMoney(333_333),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            cur = await conn.execute(
                "SELECT total_cost_minor FROM stock_balances "
                "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                (tenant.id, wh1.id, sku1.id),
            )
            bal_row = await cur.fetchone()
            assert bal_row is not None
            assert int(bal_row[0]) == 3 * 333_333 + 100

            # R5-02: replay_sku_from_checkpoint preserves exact 1_000_099 total_cost_minor & layers
            from bormosklad.modules.costing.replay import replay_sku_from_checkpoint

            await conn.execute(
                "SELECT stock_qty FROM stock_balances "
                "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s FOR UPDATE",
                (tenant.id, wh1.id, sku1.id),
            )
            await replay_sku_from_checkpoint(
                conn, tenant_id=tenant.id, warehouse_id=wh1.id, assortment_id=sku1.id
            )
            cur_after = await conn.execute(
                "SELECT total_cost_minor FROM stock_balances "
                "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                (tenant.id, wh1.id, sku1.id),
            )
            bal_after = await cur_after.fetchone()
            assert bal_after is not None
            assert int(bal_after[0]) == 1_000_099

        # Supply sku2 and sku3 for bundle move test
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-23",
                applicable=True,
                organization_id=org_id,
                warehouse_id=wh1.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku2.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(100_0000),
                    ),
                    DocumentLineCreate(
                        assortment_id=sku3.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(100_0000),
                    ),
                ],
            ),
        )

        # R4-06: Bundle move with overhead=300 adds 300 total (not 300*3=900)
        mv = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="move",
                doc_number="MV-BND",
                applicable=True,
                organization_id=org_id,
                warehouse_id=wh1.id,
                target_wh_id=wh2.id,
                overhead_minor=MinorMoney(300),
                positions=[
                    DocumentLineCreate(
                        assortment_id=bnd.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(100),
                    )
                ],
            ),
        )
        assert mv.applicable is True
        async with tenant_tx(app_pool, tenant.id) as conn:
            cur_wh2 = await conn.execute(
                "SELECT COALESCE(SUM(total_cost_minor), 0) FROM stock_balances "
                "WHERE tenant_id = %s AND warehouse_id = %s",
                (tenant.id, wh2.id),
            )
            wh2_row = await cur_wh2.fetchone()
            assert wh2_row is not None
            wh2_sum = int(wh2_row[0])
            # sku1(1/3 of 999999+100 = 333366) + sku2(1000000) + sku3(1000000) + overhead(300)
            assert wh2_sum == 333_366 + 1_000_000 + 1_000_000 + 300

            # R4-07: Bundle composition is locked after demand/move of bundle
            with pytest.raises(BormoSkladError, match="locked"):
                await set_bundle_components(
                    conn,
                    tenant.id,
                    bnd.id,
                    [BundleComponentInput(component_id=sku1.id, quantity=Qty(Decimal("2")))],
                )

        # R4-08: Inter-line duplicate tracking code rejected
        with pytest.raises(BormoSkladError, match="Duplicate tracking code"):
            await create_document(
                app_pool,
                tenant.id,
                DocumentCreate(
                    doc_type="supply",
                    doc_number="SUP-DUP-TC",
                    applicable=True,
                    organization_id=org_id,
                    warehouse_id=wh1.id,
                    positions=[
                        DocumentLineCreate(
                            assortment_id=serial_sku.id,
                            quantity=Qty(Decimal("1")),
                            price_minor=MinorMoney(100),
                            tracking_codes=["SN-001"],
                        ),
                        DocumentLineCreate(
                            assortment_id=serial_sku.id,
                            quantity=Qty(Decimal("1")),
                            price_minor=MinorMoney(100),
                            tracking_codes=["SN-001"],
                        ),
                    ],
                ),
            )

        # R4-08: block_reserved_shipment aggregates across 2 lines of same SKU
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="customerorder",
                doc_number="ORD-RES",
                applicable=True,
                organization_id=org_id,
                warehouse_id=wh2.id,
                reserve_mode="ALL",
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku2.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(200_0000),
                    )
                ],
            ),
        )
        dem_2lines = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-2L",
                applicable=False,
                organization_id=org_id,
                warehouse_id=wh2.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku2.id,
                        quantity=Qty(Decimal("0.6")),
                        price_minor=MinorMoney(200_0000),
                    ),
                    DocumentLineCreate(
                        assortment_id=sku2.id,
                        quantity=Qty(Decimal("0.6")),
                        price_minor=MinorMoney(200_0000),
                    ),
                ],
            ),
        )
        with pytest.raises(InsufficientStockError):
            await update_document(
                app_pool,
                tenant.id,
                dem_2lines.id,
                DocumentUpdate(applicable=True),
                block_reserved_shipment=True,
            )

        # R4-09: sync_entity_attributes stores "false" as False
        bool_attr = await create_attribute_definition(
            app_pool,
            tenant.id,
            AttributeDefinitionCreate(
                entity_type="product", name="is_fragile", attr_type="boolean", is_indexed=True
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            await sync_entity_attributes(
                conn,
                tenant_id=tenant.id,
                entity_type="product",
                entity_id=sku1.id,
                attributes_json={str(bool_attr.id): "false"},
            )
            cur_b = await conn.execute(
                "SELECT val_bool FROM entity_attribute_index "
                "WHERE tenant_id = %s AND entity_id = %s",
                (tenant.id, sku1.id),
            )
            row_b = await cur_b.fetchone()
            assert row_b is not None
            assert row_b[0] is False

        # R4-06: /v2/documents/{id}/trash unposts posted supply
        app = create_app()
        app.state.db_pool = app_pool
        tok = issue_scoped_token(tenant_id=tenant.id, scopes=("*",))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            r_trash = await client.post(
                f"/api/v2/documents/{sup.id}/trash",
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert r_trash.status_code == 204
        async with tenant_tx(app_pool, tenant.id) as conn:
            cur_act = await conn.execute(
                "SELECT count(*) FROM stock_ledger "
                "WHERE tenant_id = %s AND document_id = %s AND is_active = TRUE",
                (tenant.id, sup.id),
            )
            row_act = await cur_act.fetchone()
            assert row_act is not None
            assert row_act[0] == 0
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            for tbl in (
                "entity_attribute_index",
                "attribute_definitions",
                "document_commitment_releases",
                "stock_sync_state",
                "fifo_cost_layers",
                "stock_ledger",
                "stock_balances",
                "document_lines",
                "documents",
                "bundle_components",
                "assortment",
                "warehouses",
                "organizations",
            ):
                await conn.execute(
                    sql.SQL("DELETE FROM {} WHERE tenant_id = %s").format(sql.Identifier(tbl)),
                    (tenant.id,),
                )
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
