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
    CounterpartyCreate,
    OrganizationCreate,
    WarehouseCreate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_counterparty,
    create_organization,
    create_warehouse,
    get_assortment,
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


@pytest.mark.integration
async def test_phase5_new_doc_types_posting_and_unposting(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-p5docs-{uuid7().hex[:8]}", name="Phase5 Docs Tenant"),
    )
    try:
        wh1 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="Main"))
        wh2 = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="Shop"))
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org P5"))
        cp = await create_counterparty(
            app_pool, tenant.id, CounterpartyCreate(name="Marketplace MP")
        )
        sku = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(name="Item P5", buy_price_minor=MinorMoney(50_0000)),
        )

        # 1. Supply 10 units at 50 RUB
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-P5-1",
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(50_0000),
                    )
                ],
            ),
        )

        # 2. invoiceout with reserve -> linked demand releases reserve
        inv_out = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="invoiceout",
                doc_number="INV-OUT-1",
                applicable=True,
                organization_id=org.id,
                counterparty_id=cp.id,
                warehouse_id=wh1.id,
                reserve_mode="ALL",
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("3")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            row = await (
                await conn.execute(
                    "SELECT stock_qty, reserve_qty FROM stock_balances "
                    "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                    (tenant.id, wh1.id, sku.id),
                )
            ).fetchone()
            assert row == (Decimal("10.000000"), Decimal("3.000000"))

        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-INV-1",
                applicable=True,
                organization_id=org.id,
                counterparty_id=cp.id,
                warehouse_id=wh1.id,
                linked_parent_doc_ids=[inv_out.id],
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("3")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            row = await (
                await conn.execute(
                    "SELECT stock_qty, reserve_qty FROM stock_balances "
                    "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                    (tenant.id, wh1.id, sku.id),
                )
            ).fetchone()
            assert row == (Decimal("7.000000"), Decimal("0.000000"))

        # 3. commissionreportin:
        # sell 2 units at 120 RUB = 240 RUB, commission 40 RUB -> balance +200 RUB
        comm_in = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="commissionreportin",
                doc_number="COMM-IN-1",
                applicable=True,
                organization_id=org.id,
                counterparty_id=cp.id,
                warehouse_id=wh1.id,
                overhead_minor=MinorMoney(40_0000),
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(120_0000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            sb_row = await (
                await conn.execute(
                    "SELECT stock_qty FROM stock_balances "
                    "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                    (tenant.id, wh1.id, sku.id),
                )
            ).fetchone()
            assert sb_row == (Decimal("5.000000"),)
            cp_bal = await (
                await conn.execute(
                    "SELECT balance_minor FROM counterparty_balances "
                    "WHERE tenant_id = %s AND counterparty_id = %s",
                    (tenant.id, cp.id),
                )
            ).fetchone()
            # T4.3 unified sign: prior demand (+300) + commissionreportin (+200) = +500
            assert cp_bal == (500_0000,)

        # Unpost commissionreportin -> symmetric rollback of stock & counterparty balance
        await update_document(app_pool, tenant.id, comm_in.id, DocumentUpdate(applicable=False))
        async with tenant_tx(app_pool, tenant.id) as conn:
            sb_row = await (
                await conn.execute(
                    "SELECT stock_qty FROM stock_balances "
                    "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                    (tenant.id, wh1.id, sku.id),
                )
            ).fetchone()
            assert sb_row == (Decimal("7.000000"),)
            cp_bal = await (
                await conn.execute(
                    "SELECT balance_minor FROM counterparty_balances "
                    "WHERE tenant_id = %s AND counterparty_id = %s",
                    (tenant.id, cp.id),
                )
            ).fetchone()
            # After unposting commissionreportin -> back to prior demand (+300)
            assert cp_bal == (300_0000,)

        # 4. internalorder with reserve -> linked move releases reserve
        int_ord = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="internalorder",
                doc_number="INT-1",
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                target_wh_id=wh2.id,
                reserve_mode="ALL",
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(50_0000),
                    )
                ],
            ),
        )
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="move",
                doc_number="MOV-INT-1",
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh1.id,
                target_wh_id=wh2.id,
                linked_parent_doc_ids=[int_ord.id],
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(50_0000),
                    )
                ],
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            row1 = await (
                await conn.execute(
                    "SELECT stock_qty, reserve_qty FROM stock_balances "
                    "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                    (tenant.id, wh1.id, sku.id),
                )
            ).fetchone()
            row2 = await (
                await conn.execute(
                    "SELECT stock_qty FROM stock_balances "
                    "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                    (tenant.id, wh2.id, sku.id),
                )
            ).fetchone()
            assert row1 == (Decimal("5.000000"), Decimal("0.000000"))
            assert row2 == (Decimal("2.000000"),)

        # 5. pricelist updates assortment.sale_prices
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="pricelist",
                doc_number="PL-1",
                applicable=True,
                organization_id=org.id,
                attributes_json={"price_type": "retail"},
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(199_0000),
                    )
                ],
            ),
        )
        updated_sku = await get_assortment(app_pool, tenant.id, sku.id)
        assert updated_sku is not None
        assert any(
            isinstance(p.get("priceType"), dict)
            and p["priceType"].get("name") == "retail"
            and p.get("value") == 199_0000
            for p in updated_sku.sale_prices
        )
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM procrastinate_jobs WHERE args->>'tenant_id' = %s",
                (str(tenant.id),),
            )
            await conn.execute(
                "DELETE FROM counterparty_balances WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
            await conn.execute(
                "DELETE FROM document_commitment_releases WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM document_links WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM counterparties WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
