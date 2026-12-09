"""Integration tests for TODO4 Phase 3 (R4-11..R4-12) against PostgreSQL 18."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

import httpx
import pytest

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, WarehouseCreate
from bormosklad.modules.catalog.service import create_assortment, create_warehouse
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.integrations.webhooks import (
    WebhookCreate,
    create_webhook,
    enqueue_webhook_deliveries,
)
from bormosklad.services.posting import create_document
from bormosklad.workers.tasks import ensure_future_partitions_task

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_r4_11_r4_12_api_webhooks_and_partitions(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="Phase 3 Corp", slug=f"p3-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id
    token = issue_scoped_token(tenant_id=t_id, scopes=("*",))

    wh = await create_warehouse(app_pool, t_id, WarehouseCreate(name="Main"))
    prod = await create_assortment(app_pool, t_id, AssortmentCreate(name="Item", kind="product"))
    async with tenant_tx(app_pool, t_id) as conn:
        org_id = uuid7()
        await conn.execute(
            "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
            (org_id, t_id, "Org P3"),
        )
    supply = await create_document(
        app_pool,
        t_id,
        DocumentCreate(
            doc_type="supply",
            doc_number="SUP-P3",
            organization_id=org_id,
            warehouse_id=wh.id,
            applicable=True,
            positions=[
                DocumentLineCreate(
                    assortment_id=prod.id,
                    quantity=Qty(Decimal("5")),
                    price_minor=MinorMoney(10000),
                )
            ],
        ),
    )

    # R4-11: Webhook enqueue with Decimal payload succeeds
    await create_webhook(
        app_pool,
        t_id,
        WebhookCreate(entity_type="demand", action="CREATE", url="https://example.com/wh"),
    )
    async with tenant_tx(app_pool, t_id) as conn:
        queued = await enqueue_webhook_deliveries(
            conn,
            tenant_id=t_id,
            entity_type="demand",
            action="CREATE",
            entity_id=uuid7(),
            payload={"qty": Decimal("12.345")},
        )
        assert len(queued) == 1

    # R4-12: ensure_future_partitions_task runs cleanly
    created_parts = await ensure_future_partitions_task(months_ahead=3, pool=admin_pool)
    assert created_parts >= 8

    app = create_app()
    app.state.db_pool = app_pool
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # R4-11: /states and /scenarios reachable (not shadowed by /{document_id})
        r_states = await client.get(
            "/api/v2/documents/states", params={"doc_type": "demand"}, headers=headers
        )
        assert r_states.status_code == 200
        r_scenarios = await client.post("/api/v2/documents/scenarios", json={}, headers=headers)
        assert r_scenarios.status_code == 422
        assert r_scenarios.json()["detail"][0]["loc"][0] == "body"

        # R4-11: DLQ replay on missing UUID returns 404
        r_dlq = await client.post(
            f"/api/v2/integrations/webhooks/dlq/{uuid7()}/replay", headers=headers
        )
        assert r_dlq.status_code == 404

        # R4-11: Remap PUT with wrong entity_type returns 404
        r_wrong_type = await client.put(
            f"/api/remap/1.2/entity/demand/{supply.id}",
            headers=headers,
            json={"name": "hijack"},
        )
        assert r_wrong_type.status_code == 404

        # R4-11: Remap profit report with unknown group_by returns 404
        r_profit = await client.get("/api/remap/1.2/report/profit/invalid_group", headers=headers)
        assert r_profit.status_code == 404
