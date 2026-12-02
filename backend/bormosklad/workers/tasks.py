"""Background tasks registered with Procrastinate."""

from __future__ import annotations

from bormosklad.workers.app import worker_app


@worker_app.task(name="costing.repost_sku", queue="costing")
async def repost_sku(tenant_id: str, warehouse_id: str, assortment_id: str) -> None:
    """Async FIFO/AVCO backdated replay task (implemented in Phase 0)."""
    _ = (tenant_id, warehouse_id, assortment_id)
