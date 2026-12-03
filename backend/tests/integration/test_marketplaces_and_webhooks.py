"""Integration tests for P2-06 (marketplaces) and P2-08 (webhooks + DLQ)."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, OrganizationCreate, WarehouseCreate
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_organization,
    create_warehouse,
)
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.integrations.marketplaces.adapters import (
    InMemoryStubAdapter,
    TokenBucket,
    reconcile_channel,
    sync_channel_batch,
)
from bormosklad.modules.integrations.marketplaces.state_table import (
    create_marketplace_channel,
    register_sku_sync_mapping,
)
from bormosklad.modules.integrations.webhooks import (
    WebhookCreate,
    create_webhook,
    enqueue_webhook_deliveries,
    record_delivery_failure_to_dlq,
    replay_dlq_entry,
)
from bormosklad.services.posting import create_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_marketplace_sync_reconciliation_and_webhook_dlq(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-mp-{uuid7().hex[:8]}", name="MP Tenant"),
    )
    try:
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="MP WH"))
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org MP"))
        sku = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="MP Item"))

        ch = await create_marketplace_channel(
            app_pool,
            tenant.id,
            provider="ozon",
            name="Ozon Main",
            warehouse_id=wh.id,
            safety_buffer=2,
        )
        await register_sku_sync_mapping(
            app_pool,
            tenant.id,
            channel_id=ch.id,
            warehouse_id=wh.id,
            assortment_id=sku.id,
            external_sku="OZON-123",
        )

        # Post supply of 10 -> target_qty = 10 - 2 (safety_buffer) = 8, dirty = TRUE
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="MP-SUP-1",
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

        adapter = InMemoryStubAdapter("ozon")
        bucket = TokenBucket(capacity=5, refill_per_sec=5)
        pushed = await sync_channel_batch(app_pool, tenant.id, ch.id, adapter, bucket=bucket)
        assert pushed == 1
        assert adapter.storefront["OZON-123"] == 8

        # Simulate storefront drift -> reconciliation detects mismatch and bumps version
        adapter.storefront["OZON-123"] = 5
        mismatches = await reconcile_channel(app_pool, tenant.id, ch.id, adapter)
        assert mismatches == 1
        pushed2 = await sync_channel_batch(app_pool, tenant.id, ch.id, adapter, bucket=bucket)
        assert pushed2 == 1
        assert adapter.storefront["OZON-123"] == 8

        # Webhooks + X-Lognex-WebHook-Disable + DLQ replay
        await create_webhook(
            app_pool,
            tenant.id,
            WebhookCreate(url="https://example.test/hook", action="CREATE", entity_type="demand"),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            skipped = await enqueue_webhook_deliveries(
                conn,
                tenant_id=tenant.id,
                entity_type="demand",
                entity_id=uuid7(),
                action="CREATE",
                payload={"id": "1"},
                disable_webhooks=True,
            )
            assert skipped == []
            created = await enqueue_webhook_deliveries(
                conn,
                tenant_id=tenant.id,
                entity_type="demand",
                entity_id=uuid7(),
                action="CREATE",
                payload={"id": "2"},
            )
            assert len(created) == 1
            delivery_id = created[0]

        dlq_id = await record_delivery_failure_to_dlq(
            app_pool, tenant.id, delivery_id, "HTTP 502 Bad Gateway"
        )
        replayed_delivery = await replay_dlq_entry(app_pool, tenant.id, dlq_id)
        assert replayed_delivery == delivery_id
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM procrastinate_jobs WHERE args->>'tenant_id' = %s",
                (str(tenant.id),),
            )
            await conn.execute("DELETE FROM webhook_dlq WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM webhook_deliveries WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM webhooks WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_sync_state WHERE tenant_id = %s", (tenant.id,))
            await conn.execute(
                "DELETE FROM marketplace_channels WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
