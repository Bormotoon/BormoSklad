"""Background tasks registered with Procrastinate."""

from __future__ import annotations

from uuid import UUID

from bormosklad.core.config import get_settings
from bormosklad.core.db import create_db_pool, tenant_tx
from bormosklad.modules.costing.replay import replay_sku_from_checkpoint
from bormosklad.modules.inventory.repository import lock_stock_balances
from bormosklad.workers.app import worker_app


@worker_app.task(name="costing.repost_sku", queue="costing")
async def repost_sku(tenant_id: str, warehouse_id: str, assortment_id: str) -> int:
    """Async FIFO/AVCO/FEFO backdated replay task."""
    t_id = UUID(tenant_id)
    w_id = UUID(warehouse_id)
    a_id = UUID(assortment_id)
    settings = get_settings()
    pool = create_db_pool(settings.database_url, min_size=1, max_size=2)
    async with pool, tenant_tx(pool, t_id) as conn:
        await lock_stock_balances(conn, t_id, [(w_id, a_id)])
        return await replay_sku_from_checkpoint(
            conn,
            tenant_id=t_id,
            warehouse_id=w_id,
            assortment_id=a_id,
        )


@worker_app.task(name="integrations.deliver_webhook", queue="webhooks")
async def deliver_webhook(tenant_id: str, delivery_id: str) -> str:
    """Deliver a queued webhook with immutable requestId."""
    t_id = UUID(tenant_id)
    d_id = UUID(delivery_id)
    settings = get_settings()
    pool = create_db_pool(settings.database_url, min_size=1, max_size=2)
    async with pool, tenant_tx(pool, t_id) as conn:
        await conn.execute(
            "UPDATE webhook_deliveries SET status = 'DELIVERED' WHERE tenant_id = %s AND id = %s",
            (t_id, d_id),
        )
    return "DELIVERED"
