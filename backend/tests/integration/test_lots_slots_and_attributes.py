"""Integration tests for P2-03 (lots, serials, slots) and P2-04 (dual-rep attributes)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from bormosklad.api.remap12.filter_compiler import compile_remap_filter
from bormosklad.core.db import fetch_all_sa, tenant_tx
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.attributes import (
    AttributeDefinitionCreate,
    CustomEntityCreate,
    create_attribute_definition,
    create_custom_entity,
    sync_entity_attributes,
)
from bormosklad.modules.catalog.schemas import AssortmentCreate, OrganizationCreate, WarehouseCreate
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_organization,
    create_warehouse,
)
from bormosklad.modules.catalog.tables import assortment_table
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.inventory.lots_slots import (
    WarehouseSlotCreate,
    create_warehouse_slot,
    suggest_fefo_lots,
)
from bormosklad.services.posting import create_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_lots_slots_serials_and_dual_attributes(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-p2-34-{uuid7().hex[:8]}", name="Lots & Attrs"),
    )
    try:
        wh = await create_warehouse(
            app_pool, tenant.id, WarehouseCreate(name="Slot WH", address_storage=True)
        )
        slot = await create_warehouse_slot(
            app_pool,
            tenant.id,
            WarehouseSlotCreate(warehouse_id=wh.id, zone_name="A", name="A-01-01"),
        )
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org"))

        lot_sku = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="Milk", tracking_type="LOT")
        )
        lot1 = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(
                kind="consignment",
                parent_id=lot_sku.id,
                name="Lot1",
                expiry_date=date(2026, 5, 1),
            ),
        )
        serial_sku = await create_assortment(
            app_pool, tenant.id, AssortmentCreate(name="Phone", tracking_type="SERIAL")
        )

        # Supply into slot + lot
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-LOT-1",
                moment=datetime.now(UTC),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=lot_sku.id,
                        lot_id=lot1.id,
                        slot_id=slot.id,
                        quantity=Qty(Decimal("5")),
                        price_minor=MinorMoney(50_0000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            picks = await suggest_fefo_lots(
                conn,
                tenant_id=tenant.id,
                warehouse_id=wh.id,
                assortment_id=lot_sku.id,
                requested_qty=Decimal("3"),
            )
            assert picks == [(lot1.id, Decimal("3.000000"))]

        # Serial tracking validation: missing serial fails, valid serial succeeds
        with pytest.raises(BormoSkladError):
            await create_document(
                app_pool,
                tenant.id,
                DocumentCreate(
                    doc_type="supply",
                    doc_number="SUP-SER-BAD",
                    applicable=True,
                    organization_id=org.id,
                    warehouse_id=wh.id,
                    positions=[
                        DocumentLineCreate(
                            assortment_id=serial_sku.id,
                            quantity=Qty(Decimal("2")),
                            tracking_codes=["SN-1"],
                        )
                    ],
                ),
            )

        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-SER-OK",
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=serial_sku.id,
                        quantity=Qty(Decimal("2")),
                        tracking_codes=["SN-1", "SN-2"],
                    )
                ],
            ),
        )

        # Dual-representation custom attributes + EXISTS filter
        attr_def = await create_attribute_definition(
            app_pool,
            tenant.id,
            AttributeDefinitionCreate(
                entity_type="product",
                name="Brand",
                attr_type="string",
                is_indexed=True,
            ),
        )
        ce_type = uuid7()
        ce = await create_custom_entity(
            app_pool, tenant.id, CustomEntityCreate(entity_type_id=ce_type, name="Acme")
        )
        assert ce.name == "Acme"

        async with tenant_tx(app_pool, tenant.id) as conn:
            await sync_entity_attributes(
                conn,
                tenant_id=tenant.id,
                entity_type="product",
                entity_id=lot_sku.id,
                attributes_json={str(attr_def.id): "BioFarm"},
            )
            preds = compile_remap_filter("product", f"attr.{attr_def.id}=BioFarm")
            stmt = sa.select(assortment_table).where(
                assortment_table.c.tenant_id == tenant.id, *preds
            )
            rows = await fetch_all_sa(conn, stmt)
            assert len(rows) == 1
            assert rows[0]["id"] == lot_sku.id
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM entity_attribute_index WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute(
                "DELETE FROM attribute_definitions WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM custom_entities WHERE tenant_id = %s", (tenant.id,))
            await conn.execute(
                "DELETE FROM stock_lot_slot_balances WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouse_slots WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
