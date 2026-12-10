"""Integration tests for Phase 5 Enterprise features (Min-Max, Wave Picking, ABC/XYZ, Files)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    CounterpartyCreate,
    OrganizationCreate,
    WarehouseCreate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_counterparty,
    create_organization,
    create_warehouse,
)
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.inventory.lots_slots import WarehouseSlotCreate, create_warehouse_slot
from bormosklad.modules.inventory.replenishment_and_waves import (
    ReorderRuleCreate,
    build_wave_picking_list,
    create_reorder_rule,
    evaluate_reorder_rules,
)
from bormosklad.modules.reporting.service import get_abc_xyz_forecast_report
from bormosklad.services.posting import create_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_minmax_reorder_wave_picking_and_abc_xyz(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-p5-{uuid7().hex[:8]}", name="Phase5 Enterprise Tenant"),
    )
    try:
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="Main WH"))
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org P5"))
        supplier = await create_counterparty(
            app_pool, tenant.id, CounterpartyCreate(name="Supplier 1")
        )
        sku_a = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(name="Alpha SKU", buy_price_minor=MinorMoney(100_0000)),
        )
        sku_b = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(name="Beta SKU", buy_price_minor=MinorMoney(20_0000)),
        )

        # Create slots in different zones with sort_order
        slot_b = await create_warehouse_slot(
            app_pool,
            tenant.id,
            WarehouseSlotCreate(warehouse_id=wh.id, zone_name="B", name="B-01"),
        )
        slot_a = await create_warehouse_slot(
            app_pool,
            tenant.id,
            WarehouseSlotCreate(warehouse_id=wh.id, zone_name="A", name="A-01"),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            await conn.execute(
                "UPDATE warehouse_slots SET sort_order = 10 WHERE tenant_id = %s AND id = %s",
                (tenant.id, slot_b.id),
            )
            await conn.execute(
                "UPDATE warehouse_slots SET sort_order = 1 WHERE tenant_id = %s AND id = %s",
                (tenant.id, slot_a.id),
            )

        # Supply 20 of sku_a into slot_b, 20 of sku_b into slot_a
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-W1",
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_a.id,
                        slot_id=slot_b.id,
                        quantity=Qty(Decimal("20")),
                        price_minor=MinorMoney(100_0000),
                    ),
                    DocumentLineCreate(
                        assortment_id=sku_b.id,
                        slot_id=slot_a.id,
                        quantity=Qty(Decimal("20")),
                        price_minor=MinorMoney(20_0000),
                    ),
                ],
            ),
        )

        # Customer order for wave picking
        ord1 = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="customerorder",
                doc_number="CO-W1",
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_a.id,
                        quantity=Qty(Decimal("5")),
                        price_minor=MinorMoney(200_0000),
                    ),
                    DocumentLineCreate(
                        assortment_id=sku_b.id,
                        quantity=Qty(Decimal("3")),
                        price_minor=MinorMoney(50_0000),
                    ),
                ],
            ),
        )
        wave = await build_wave_picking_list(app_pool, tenant.id, [ord1.id])
        assert len(wave) == 2
        # Zone A must come before Zone B
        assert wave[0].zone_name == "A"
        assert wave[0].assortment_id == sku_b.id
        assert wave[1].zone_name == "B"
        assert wave[1].assortment_id == sku_a.id

        # Post a demand for ABC/XYZ + stockout forecast
        now = datetime.now(UTC)
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-ABC-1",
                moment=now,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku_a.id,
                        slot_id=slot_b.id,
                        quantity=Qty(Decimal("18")),
                        price_minor=MinorMoney(500_0000),
                    ),
                    DocumentLineCreate(
                        assortment_id=sku_b.id,
                        slot_id=slot_a.id,
                        quantity=Qty(Decimal("2")),
                        price_minor=MinorMoney(50_0000),
                    ),
                ],
            ),
        )
        abc_rows = await get_abc_xyz_forecast_report(
            app_pool, tenant.id, now - timedelta(days=7), now + timedelta(days=1)
        )
        assert len(abc_rows) == 2
        assert abc_rows[0].assortment_id == sku_a.id
        assert abc_rows[0].abc_class == "A"
        assert abc_rows[0].days_until_stockout is not None

        # Min-Max reorder rule:
        # sku_a has 2 left (< min_qty 10), max_qty 25, multiple_qty 6 -> ceil(23/6)*6 = 24
        await create_reorder_rule(
            app_pool,
            tenant.id,
            ReorderRuleCreate(
                warehouse_id=wh.id,
                assortment_id=sku_a.id,
                min_qty=Qty(Decimal("10")),
                max_qty=Qty(Decimal("25")),
                multiple_qty=Qty(Decimal("6")),
                route="BUY",
                preferred_counterparty_id=supplier.id,
            ),
        )
        eval_res = await evaluate_reorder_rules(
            app_pool, tenant.id, warehouse_id=wh.id, auto_create_drafts=True
        )
        assert len(eval_res) == 1
        assert eval_res[0].order_qty == Decimal("24.000000")
        assert eval_res[0].created_draft_id is not None
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM procrastinate_jobs WHERE args->>'tenant_id' = %s",
                (str(tenant.id),),
            )
            await conn.execute("DELETE FROM reorder_rules WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute(
                "DELETE FROM stock_lot_slot_balances WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouse_slots WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM counterparties WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))


@pytest.mark.integration
async def test_entity_files_images_and_sse_stream(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    import base64

    from httpx import ASGITransport, AsyncClient

    from bormosklad.api.app import create_app
    from bormosklad.api.auth import issue_scoped_token
    from bormosklad.modules.catalog.files_service import (
        EntityFileCreate,
        delete_entity_file,
        get_entity_file,
        list_entity_files,
        save_entity_file,
    )

    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-files-{uuid7().hex[:8]}", name="Files & SSE Tenant"),
    )
    try:
        sku = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Photo SKU"))
        raw_png = b"\x89PNG\r\n\x1a\nfake-image-bytes"
        saved = await save_entity_file(
            app_pool,
            tenant.id,
            entity_type="assortment",
            entity_id=sku.id,
            payload=EntityFileCreate(
                filename="photo.png",
                content_type="image/png",
                content_b64=base64.b64encode(raw_png).decode("ascii"),
                kind="image",
            ),
        )
        assert saved.size_bytes == len(raw_png)
        listed = await list_entity_files(
            app_pool, tenant.id, entity_type="assortment", entity_id=sku.id, kind="image"
        )
        assert len(listed) == 1
        fetched = await get_entity_file(app_pool, tenant.id, saved.id)
        assert fetched is not None
        assert base64.b64decode(fetched.content_b64) == raw_png

        assert await delete_entity_file(
            app_pool, tenant.id, entity_type="assortment", entity_id=sku.id, file_id=saved.id
        )

        # Verify SSE /api/v2/events/stream
        token = issue_scoped_token(
            tenant_id=tenant.id,
            scopes=("*",),
        )
        app = create_app()
        app.state.db_pool = app_pool
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get(
                "/api/v2/events/stream",
                params={"max_events": 1},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert resp.status_code == 200
            assert "text/event-stream" in resp.headers["content-type"]
            assert "event: status" in resp.text
            assert "dirty_sync_count" in resp.text
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM entity_files WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM roles WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))


@pytest.mark.integration
async def test_marketplace_realization_import_and_fbs_zpl_stickers(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    from bormosklad.modules.integrations.marketplaces.adapters import MarketplaceRealizationLine
    from bormosklad.modules.integrations.marketplaces.fbs_and_reports import (
        FbsShipmentCreate,
        bind_fbs_sgtin,
        create_fbs_shipment,
        generate_fbs_shipment_zpl,
        import_marketplace_realization_report,
    )
    from bormosklad.modules.integrations.marketplaces.state_table import (
        create_marketplace_channel,
        register_sku_sync_mapping,
    )
    from bormosklad.services.posting import create_document_in_tx

    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-fbs-{uuid7().hex[:8]}", name="FBS & Realization Tenant"),
    )
    try:
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="FBS WH"))
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org FBS"))
        mp_cp = await create_counterparty(
            app_pool, tenant.id, CounterpartyCreate(name="Wildberries LLC")
        )
        sku = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(name="FBS Product", buy_price_minor=MinorMoney(100_0000)),
        )
        # Supply 10 units at 100 RUB
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-FBS-1",
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )
        channel = await create_marketplace_channel(
            app_pool,
            tenant.id,
            provider="wildberries",
            name="WB Main",
            warehouse_id=wh.id,
        )
        await register_sku_sync_mapping(
            app_pool,
            tenant.id,
            channel_id=channel.id,
            warehouse_id=wh.id,
            assortment_id=sku.id,
            external_sku="WB-ART-1",
        )

        # 1. Import realization report -> posted commissionreportin, FIFO, balance
        async def _create_comm(
            conn: AsyncConnection, t_id: object, doc_d: dict[str, object]
        ) -> object:
            from typing import Any, cast

            d = cast("dict[str, Any]", doc_d)
            lines = [
                DocumentLineCreate(
                    assortment_id=p["assortment_id"],
                    quantity=Qty(p["quantity"]),
                    price_minor=MinorMoney(int(p["price_minor"])),
                )
                for p in d["positions"]
            ]
            created = await create_document_in_tx(
                conn,
                tenant.id,
                DocumentCreate(
                    doc_type="commissionreportin",
                    doc_number=str(d["doc_number"]),
                    applicable=True,
                    organization_id=org.id,
                    counterparty_id=mp_cp.id,
                    warehouse_id=wh.id,
                    overhead_minor=MinorMoney(int(d["overhead_minor"])),
                    attributes_json=dict(d["attributes_json"]),
                    positions=lines,
                ),
            )
            return created.id

        res = await import_marketplace_realization_report(
            app_pool,
            tenant.id,
            channel_id=channel.id,
            doc_number="WB-REP-1",
            lines=[
                MarketplaceRealizationLine(
                    external_sku="WB-ART-1",
                    qty_sold=Decimal("4"),
                    gross_sales_minor=MinorMoney(1000_0000),
                    commission_minor=MinorMoney(150_0000),
                    logistics_minor=MinorMoney(50_0000),
                )
            ],
            organization_id=org.id,
            counterparty_id=mp_cp.id,
            create_commission_doc_cb=_create_comm,  # type: ignore[arg-type]
        )
        assert res.lines_imported == 1
        assert res.total_commission_minor == MinorMoney(150_0000)
        assert res.total_logistics_minor == MinorMoney(50_0000)

        async with tenant_tx(app_pool, tenant.id) as conn:
            sb = await (
                await conn.execute(
                    "SELECT stock_qty FROM stock_balances "
                    "WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s",
                    (tenant.id, wh.id, sku.id),
                )
            ).fetchone()
            assert sb == (Decimal("6.000000"),)
            bal = await (
                await conn.execute(
                    "SELECT balance_minor FROM counterparty_balances "
                    "WHERE tenant_id = %s AND counterparty_id = %s",
                    (tenant.id, mp_cp.id),
                )
            ).fetchone()
            # 1000 RUB - (150 + 50) RUB = 800 RUB
            assert bal == (800_0000,)

        # 2. FBS 2.0 shipment -> bind SGTIN -> generate ZPL sticker via bormosklad_core
        ord_doc = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="customerorder",
                doc_number="WB-ORD-1",
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
            ),
        )
        ship = await create_fbs_shipment(
            app_pool,
            tenant.id,
            FbsShipmentCreate(
                channel_id=channel.id,
                external_supply_id="WB-GI-777",
                name="Поставка WB #777",
                order_doc_ids=[ord_doc.id],
            ),
        )
        ship_sgtin = await bind_fbs_sgtin(
            app_pool,
            tenant.id,
            ship.id,
            order_doc_id=ord_doc.id,
            sgtin_codes=["010460000000000121XYZ"],
        )
        assert ship_sgtin is not None
        assert "010460000000000121XYZ" in ship_sgtin.sgtin_map_json[str(ord_doc.id)]

        packed = await generate_fbs_shipment_zpl(app_pool, tenant.id, ship.id)
        assert packed is not None
        assert packed.status == "PACKED"
        assert packed.sticker_zpl is not None
        assert "^XA" in packed.sticker_zpl
        assert "WB-GI-777" in packed.sticker_zpl
        assert "Orders: 1" in packed.sticker_zpl
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM procrastinate_jobs WHERE args->>'tenant_id' = %s",
                (str(tenant.id),),
            )
            await conn.execute("DELETE FROM fbs_shipments WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_sync_state WHERE tenant_id = %s", (tenant.id,))
            await conn.execute(
                "DELETE FROM marketplace_channels WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute(
                "DELETE FROM counterparty_balances WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM counterparties WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
