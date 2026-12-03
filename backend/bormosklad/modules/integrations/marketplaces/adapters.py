"""Marketplace protocol adapters (Ozon, WB, Yandex Market), Token Bucket & Reconciliation."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING, Protocol

from psycopg.rows import dict_row

from bormosklad.core.db import tenant_tx
from bormosklad.modules.integrations.marketplaces.state_table import (
    DirtySyncItem,
    claim_dirty_sync_batch,
    mark_sync_cooldown,
    mark_sync_success,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


class TokenBucket:
    """Thread-safe Token Bucket rate limiter for marketplace API calls."""

    def __init__(self, *, capacity: int = 10, refill_per_sec: int = 5) -> None:
        self.capacity = capacity
        self.refill_per_sec = refill_per_sec
        self._tokens = capacity
        self._last_ns = time.monotonic_ns()
        self._lock = threading.Lock()

    def try_acquire(self, tokens: int = 1) -> bool:
        with self._lock:
            now_ns = time.monotonic_ns()
            elapsed_ms = (now_ns - self._last_ns) // 1_000_000
            refill = (elapsed_ms * self.refill_per_sec) // 1_000
            if refill > 0:
                self._tokens = min(self.capacity, self._tokens + int(refill))
                self._last_ns = now_ns
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False


class MarketplaceAdapter(Protocol):
    provider: str

    async def push_stocks(self, items: Sequence[DirtySyncItem]) -> None: ...

    async def fetch_stocks(self, external_skus: Sequence[str]) -> dict[str, int]: ...


class InMemoryStubAdapter:
    """Deterministic stub/mock adapter for Ozon, Wildberries, and Yandex Market."""

    def __init__(self, provider: str) -> None:
        self.provider = provider
        self.storefront: dict[str, int] = {}
        self.push_calls: int = 0

    async def push_stocks(self, items: Sequence[DirtySyncItem]) -> None:
        self.push_calls += 1
        for item in items:
            self.storefront[item.external_sku] = item.target_qty

    async def fetch_stocks(self, external_skus: Sequence[str]) -> dict[str, int]:
        return {sku: self.storefront.get(sku, 0) for sku in external_skus}


async def sync_channel_batch(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    channel_id: UUID,
    adapter: MarketplaceAdapter,
    *,
    bucket: TokenBucket | None = None,
) -> int:
    """Claim dirty rows and push to marketplace adapter inside `tenant_tx`."""
    if bucket is not None and not bucket.try_acquire():
        return 0

    async with tenant_tx(pool, tenant_id) as conn:
        items = await claim_dirty_sync_batch(conn, tenant_id, channel_id)
        if not items:
            return 0
        try:
            await adapter.push_stocks(items)
            await mark_sync_success(conn, tenant_id, channel_id, items)
            return len(items)
        except Exception as exc:
            await mark_sync_cooldown(conn, tenant_id, channel_id, items, str(exc))
            return 0


async def reconcile_channel(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    channel_id: UUID,
    adapter: MarketplaceAdapter,
) -> int:
    """Hourly reconciliation: compare storefront stock vs `target_qty`, bump `version` on drift."""
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT warehouse_id, assortment_id, external_sku, target_qty
            FROM stock_sync_state
            WHERE tenant_id = %s AND channel_id = %s
            """,
            (tenant_id, channel_id),
        )
        rows = await cur.fetchall()
        if not rows:
            return 0

        remote = await adapter.fetch_stocks([str(r["external_sku"]) for r in rows])
        mismatches = 0
        for r in rows:
            sku = str(r["external_sku"])
            expected = int(r["target_qty"])
            if remote.get(sku, -1) != expected:
                mismatches += 1
                await conn.execute(
                    """
                    UPDATE stock_sync_state
                    SET version = version + 1, updated_at = NOW()
                    WHERE tenant_id = %s
                      AND channel_id = %s
                      AND warehouse_id = %s
                      AND assortment_id = %s
                    """,
                    (tenant_id, channel_id, r["warehouse_id"], r["assortment_id"]),
                )
        return mismatches
