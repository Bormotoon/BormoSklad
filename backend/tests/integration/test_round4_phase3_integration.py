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

    # T2.1: ensure_future_partitions_task runs strictly under app_pool (bormosklad_app!)
    created_parts = await ensure_future_partitions_task(months_ahead=6, pool=app_pool)
    assert created_parts >= 0

    from datetime import UTC, datetime

    import psycopg.errors

    now_utc = datetime.now(UTC)
    total_m = (now_utc.year * 12 + (now_utc.month - 1)) + 6
    fut_y, fut_m = divmod(total_m, 12)
    fut_part = f"stock_ledger_{fut_y}_{fut_m + 1:02d}"
    from psycopg import sql as pg_sql

    async with app_pool.connection() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute(
                pg_sql.SQL("SELECT 1 FROM {} LIMIT 1").format(pg_sql.Identifier(fut_part))
            )
    async with app_pool.connection() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("DELETE FROM stock_ledger WHERE false")
    async with app_pool.connection() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("UPDATE audit_events SET action = action WHERE false")
    async with app_pool.connection() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute("DELETE FROM audit_events WHERE false")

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


@pytest.mark.integration
async def test_f1_partition_drain_2028_and_privileges(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    from datetime import UTC, datetime

    import psycopg.errors
    from psycopg import sql as pg_sql

    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="F1 Partition Corp", slug=f"f1-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id
    wh = await create_warehouse(app_pool, t_id, WarehouseCreate(name="F1 WH"))
    prod = await create_assortment(app_pool, t_id, AssortmentCreate(name="F1 Item", kind="product"))
    async with tenant_tx(app_pool, t_id) as conn:
        org_id = uuid7()
        await conn.execute(
            "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
            (org_id, t_id, "F1 Org"),
        )
    doc_id = uuid7()
    doc_line_id = uuid7()
    audit_id = uuid7()
    target_dt = datetime(2028, 5, 15, 12, 0, 0, tzinfo=UTC)
    sl_part = "stock_ledger_2028_05"
    ae_part = "audit_events_2028_05"

    # Compute months_ahead dynamically so 2028-05 is always covered.
    now_utc = datetime.now(UTC)
    months_to_2028_05 = (2028 - now_utc.year) * 12 + (5 - now_utc.month)
    assert 1 <= months_to_2028_05 <= 36

    # Ensure target 2028-05 partitions do not exist beforehand so drain runs cleanly.
    async with admin_pool.connection() as conn:
        await conn.execute(pg_sql.SQL("DROP TABLE IF EXISTS {}").format(pg_sql.Identifier(sl_part)))
        await conn.execute(pg_sql.SQL("DROP TABLE IF EXISTS {}").format(pg_sql.Identifier(ae_part)))
        await conn.execute(
            """
            INSERT INTO stock_ledger (
                tenant_id, warehouse_id, assortment_id, document_id, doc_line_id,
                doc_revision, doc_type, moment, direction, qty_delta,
                inward_unit_cost_minor, computed_cost_minor, is_active
            ) VALUES (%s, %s, %s, %s, %s, 1, 'supply', %s, 1, 3.000000, 10000, 30000, TRUE)
            """,
            (t_id, wh.id, prod.id, doc_id, doc_line_id, target_dt),
        )
        await conn.execute(
            """
            INSERT INTO audit_events (
                id, tenant_id, entity_type, entity_id, action, diff_json, created_at
            ) VALUES (%s, %s, 'document', %s, 'F1_DRAIN_TEST', '{}'::jsonb, %s)
            """,
            (audit_id, t_id, doc_id, target_dt),
        )

    try:
        # Confirm both rows landed in *_default before partition creation.
        async with admin_pool.connection() as conn:
            cur = await conn.execute(
                "SELECT count(*) FROM stock_ledger_default "
                "WHERE tenant_id = %s AND document_id = %s",
                (t_id, doc_id),
            )
            row = await cur.fetchone()
            assert row is not None
            assert int(row[0]) == 1
            cur2 = await conn.execute(
                "SELECT count(*) FROM audit_events_default WHERE tenant_id = %s AND id = %s",
                (t_id, audit_id),
            )
            row2 = await cur2.fetchone()
            assert row2 is not None
            assert int(row2[0]) == 1

        # Execute strictly under non-owner app_pool (bormosklad_app).
        created_parts = await ensure_future_partitions_task(
            months_ahead=months_to_2028_05, pool=app_pool
        )
        assert created_parts >= 2

        # Verify rows were drained from *_default into the new 2028_05 child partitions.
        async with admin_pool.connection() as conn:
            cur_sl_def = await conn.execute(
                "SELECT count(*) FROM stock_ledger_default "
                "WHERE tenant_id = %s AND document_id = %s",
                (t_id, doc_id),
            )
            r_sl_def = await cur_sl_def.fetchone()
            assert r_sl_def is not None
            assert int(r_sl_def[0]) == 0

            cur_sl_new = await conn.execute(
                pg_sql.SQL(
                    "SELECT count(*) FROM {} WHERE tenant_id = %s AND document_id = %s"
                ).format(pg_sql.Identifier(sl_part)),
                (t_id, doc_id),
            )
            r_sl_new = await cur_sl_new.fetchone()
            assert r_sl_new is not None
            assert int(r_sl_new[0]) == 1

            cur_ae_def = await conn.execute(
                "SELECT count(*) FROM audit_events_default WHERE tenant_id = %s AND id = %s",
                (t_id, audit_id),
            )
            r_ae_def = await cur_ae_def.fetchone()
            assert r_ae_def is not None
            assert int(r_ae_def[0]) == 0

            cur_ae_new = await conn.execute(
                pg_sql.SQL("SELECT count(*) FROM {} WHERE tenant_id = %s AND id = %s").format(
                    pg_sql.Identifier(ae_part)
                ),
                (t_id, audit_id),
            )
            r_ae_new = await cur_ae_new.fetchone()
            assert r_ae_new is not None
            assert int(r_ae_new[0]) == 1

        # Verify bormosklad_app has zero direct SELECT privilege on the new 2028_05 partitions.
        for child_part in (sl_part, ae_part):
            async with app_pool.connection() as conn:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    await conn.execute(
                        pg_sql.SQL("SELECT 1 FROM {} LIMIT 1").format(pg_sql.Identifier(child_part))
                    )
    finally:
        async with admin_pool.connection() as conn:
            await conn.execute(
                "DELETE FROM stock_ledger WHERE tenant_id = %s AND document_id = %s",
                (t_id, doc_id),
            )
            await conn.execute(
                "DELETE FROM audit_events WHERE tenant_id = %s AND id = %s",
                (t_id, audit_id),
            )
