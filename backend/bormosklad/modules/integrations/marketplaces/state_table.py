"""Marketplace State Table (`stock_sync_state`) with FOR UPDATE SKIP LOCKED claiming."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID  # noqa: TC003

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from bormosklad.core.db import tenant_tx
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

MarketplaceProvider = Literal["ozon", "wildberries", "yandex_market"]


class SyncChannelRead(BaseModel):
    id: UUID
    tenant_id: UUID
    provider: MarketplaceProvider
    name: str
    warehouse_id: UUID
    safety_buffer: int
    enabled: bool


class DirtySyncItem(BaseModel):
    channel_id: UUID
    warehouse_id: UUID
    assortment_id: UUID
    external_sku: str
    target_qty: int
    version: int


async def create_marketplace_channel(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    provider: MarketplaceProvider,
    name: str,
    warehouse_id: UUID,
    safety_buffer: int = 0,
    credentials_json: dict[str, Any] | None = None,
) -> SyncChannelRead:
    cid = uuid7()
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO marketplace_channels (
                id, tenant_id, provider, name, warehouse_id,
                safety_buffer, credentials_json, enabled
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE)
            RETURNING id, tenant_id, provider, name, warehouse_id, safety_buffer, enabled
            """,
            (
                cid,
                tenant_id,
                provider,
                name,
                warehouse_id,
                safety_buffer,
                Jsonb(credentials_json or {}),
            ),
        )
        row = await cur.fetchone()
    assert row is not None
    return SyncChannelRead.model_validate(row)


async def register_sku_sync_mapping(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    channel_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    external_sku: str,
) -> None:
    async with tenant_tx(pool, tenant_id) as conn:
        await conn.execute(
            """
            INSERT INTO stock_sync_state (
                tenant_id, channel_id, warehouse_id, assortment_id,
                external_sku, target_qty, version, synced_version
            ) VALUES (%s, %s, %s, %s, %s, 0, 1, 0)
            ON CONFLICT (tenant_id, channel_id, warehouse_id, assortment_id) DO UPDATE
            SET external_sku = EXCLUDED.external_sku,
                version = stock_sync_state.version + 1,
                updated_at = NOW()
            """,
            (tenant_id, channel_id, warehouse_id, assortment_id, external_sku),
        )


async def bump_sync_state_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_ids: Sequence[UUID],
) -> None:
    """Atomically recompute `target_qty` and increment `version` inside document posting tx."""
    if not assortment_ids:
        return
    await conn.execute(
        """
        UPDATE stock_sync_state AS s
        SET
            target_qty = GREATEST(
                0,
                COALESCE(sb.available_qty, 0)::int - COALESCE(mc.safety_buffer, 0)
            ),
            version = s.version + 1,
            updated_at = NOW()
        FROM marketplace_channels AS mc
        LEFT JOIN stock_balances AS sb
          ON sb.tenant_id = mc.tenant_id
         AND sb.warehouse_id = mc.warehouse_id
         AND sb.assortment_id = ANY(%s)
        WHERE s.tenant_id = %s
          AND s.channel_id = mc.id
          AND s.warehouse_id = %s
          AND s.assortment_id = ANY(%s)
          AND mc.enabled = TRUE
          AND (sb.assortment_id IS NULL OR sb.assortment_id = s.assortment_id)
        """,
        (list(assortment_ids), tenant_id, warehouse_id, list(assortment_ids)),
    )


async def claim_dirty_sync_batch(
    conn: AsyncConnection,
    tenant_id: UUID,
    channel_id: UUID,
    *,
    limit: int = 100,
) -> list[DirtySyncItem]:
    """Claim dirty rows with `FOR UPDATE SKIP LOCKED`."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT channel_id, warehouse_id, assortment_id, external_sku, target_qty, version
            FROM stock_sync_state
            WHERE tenant_id = %s
              AND channel_id = %s
              AND dirty = TRUE
              AND next_attempt_at <= NOW()
            ORDER BY priority DESC, next_attempt_at ASC
            LIMIT %s
            FOR UPDATE SKIP LOCKED
            """,
            (tenant_id, channel_id, limit),
        )
        rows = await cur.fetchall()
    return [DirtySyncItem.model_validate(r) for r in rows]


async def mark_sync_success(
    conn: AsyncConnection,
    tenant_id: UUID,
    channel_id: UUID,
    items: Sequence[DirtySyncItem],
) -> None:
    for item in items:
        await conn.execute(
            """
            UPDATE stock_sync_state
            SET synced_version = GREATEST(synced_version, %s),
                last_error = NULL,
                updated_at = NOW()
            WHERE tenant_id = %s
              AND channel_id = %s
              AND warehouse_id = %s
              AND assortment_id = %s
            """,
            (item.version, tenant_id, channel_id, item.warehouse_id, item.assortment_id),
        )


async def mark_sync_cooldown(
    conn: AsyncConnection,
    tenant_id: UUID,
    channel_id: UUID,
    items: Sequence[DirtySyncItem],
    error_message: str,
) -> None:
    """Apply 30-second cooldown on marketplace sync failure."""
    for item in items:
        await conn.execute(
            """
            UPDATE stock_sync_state
            SET next_attempt_at = NOW() + INTERVAL '30 seconds',
                last_error = %s,
                updated_at = NOW()
            WHERE tenant_id = %s
              AND channel_id = %s
              AND warehouse_id = %s
              AND assortment_id = %s
            """,
            (error_message, tenant_id, channel_id, item.warehouse_id, item.assortment_id),
        )
