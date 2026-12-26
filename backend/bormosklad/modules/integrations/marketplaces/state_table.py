"""Marketplace State Table (`stock_sync_state`) with FOR UPDATE SKIP LOCKED claiming."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID  # noqa: TC003

import sqlalchemy as sa
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel
from sqlalchemy.dialects import postgresql

from bormosklad.core.crypto import encrypt_credentials
from bormosklad.core.db import tenant_tx
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

metadata = sa.MetaData()

fbs_shipments_table = sa.Table(
    "fbs_shipments",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("channel_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("external_supply_id", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False),
    sa.Column("order_doc_ids", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), nullable=False),
    sa.Column("sgtin_map_json", postgresql.JSONB, nullable=False),
    sa.Column("sticker_zpl", sa.Text, nullable=True),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
)

MarketplaceProvider = Literal["ozon", "wildberries", "yandex_market"]


class SyncChannelRead(BaseModel):
    id: UUID
    tenant_id: UUID
    provider: MarketplaceProvider
    name: str
    warehouse_id: UUID
    safety_buffer: int
    external_warehouse_id: str | None = None
    enabled: bool


class DirtySyncItem(BaseModel):
    channel_id: UUID
    warehouse_id: UUID
    assortment_id: UUID
    external_sku: str
    external_warehouse_id: str | None = None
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
    external_warehouse_id: str | None = None,
    credentials_json: dict[str, Any] | None = None,
) -> SyncChannelRead:
    cid = uuid7()
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO marketplace_channels (
                id, tenant_id, provider, name, warehouse_id,
                safety_buffer, external_warehouse_id, credentials_json, enabled
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE)
            RETURNING id, tenant_id, provider, name, warehouse_id,
                      safety_buffer, external_warehouse_id, enabled
            """,
            (
                cid,
                tenant_id,
                provider,
                name,
                warehouse_id,
                safety_buffer,
                external_warehouse_id,
                Jsonb(encrypt_credentials(credentials_json or {})),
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
    external_warehouse_id: str | None = None,
) -> None:
    async with tenant_tx(pool, tenant_id) as conn:
        await conn.execute(
            """
            INSERT INTO stock_sync_state (
                tenant_id, channel_id, warehouse_id, assortment_id,
                external_sku, external_warehouse_id, target_qty, version, synced_version
            ) VALUES (%s, %s, %s, %s, %s, %s, 0, 1, 0)
            ON CONFLICT (tenant_id, channel_id, warehouse_id, assortment_id) DO UPDATE
            SET external_sku = EXCLUDED.external_sku,
                external_warehouse_id = COALESCE(
                    EXCLUDED.external_warehouse_id, stock_sync_state.external_warehouse_id
                ),
                version = stock_sync_state.version + 1,
                updated_at = NOW()
            """,
            (
                tenant_id,
                channel_id,
                warehouse_id,
                assortment_id,
                external_sku,
                external_warehouse_id,
            ),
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
        WITH targets AS (
            SELECT
                s.channel_id,
                s.warehouse_id,
                s.assortment_id,
                FLOOR(
                    GREATEST(0, COALESCE(sb.available_qty, 0) - COALESCE(mc.safety_buffer, 0))
                )::int AS new_qty
            FROM stock_sync_state AS s
            JOIN marketplace_channels AS mc
              ON mc.tenant_id = s.tenant_id AND mc.id = s.channel_id
            JOIN warehouses AS w
              ON w.tenant_id = s.tenant_id AND w.id = s.warehouse_id
            LEFT JOIN stock_balances AS sb
              ON sb.tenant_id = s.tenant_id
             AND sb.warehouse_id = s.warehouse_id
             AND sb.assortment_id = s.assortment_id
            WHERE s.tenant_id = %s
              AND s.warehouse_id = %s
              AND s.assortment_id = ANY(%s)
              AND mc.enabled = TRUE
              AND w.is_fbo_mirror IS FALSE
        )
        UPDATE stock_sync_state AS s
        SET
            target_qty = t.new_qty,
            version = s.version + 1,
            updated_at = NOW()
        FROM targets AS t
        WHERE s.tenant_id = %s
          AND s.channel_id = t.channel_id
          AND s.warehouse_id = t.warehouse_id
          AND s.assortment_id = t.assortment_id
        RETURNING s.channel_id
        """,
        (tenant_id, warehouse_id, list(assortment_ids), tenant_id),
    )
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT DISTINCT s.channel_id
            FROM stock_sync_state AS s
            JOIN warehouses AS w
              ON w.tenant_id = s.tenant_id AND w.id = s.warehouse_id
            WHERE s.tenant_id = %s
              AND s.warehouse_id = %s
              AND s.assortment_id = ANY(%s)
              AND s.dirty = TRUE
              AND w.is_fbo_mirror IS FALSE
            """,
            (tenant_id, warehouse_id, list(assortment_ids)),
        )
        dirty_channels = [r[0] for r in await cur.fetchall()]
    for ch_id in dirty_channels:
        await enqueue_task(
            conn,
            queue_name="marketplaces",
            task_name="integrations.sync_marketplace_channel",
            args={"tenant_id": str(tenant_id), "channel_id": str(ch_id)},
            queueing_lock=f"q:mp_sync:{tenant_id}:{ch_id}",
        )


async def claim_dirty_sync_batch(
    conn: AsyncConnection,
    tenant_id: UUID,
    channel_id: UUID,
    *,
    limit: int = 100,
) -> list[DirtySyncItem]:
    """Claim dirty rows with `FOR UPDATE SKIP LOCKED` and lease `next_attempt_at` (+60s)."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            WITH claimed AS (
                SELECT s.tenant_id, s.channel_id, s.warehouse_id, s.assortment_id
                FROM stock_sync_state AS s
                WHERE s.tenant_id = %s
                  AND s.channel_id = %s
                  AND s.dirty = TRUE
                  AND s.next_attempt_at <= NOW()
                ORDER BY s.priority DESC, s.next_attempt_at ASC
                LIMIT %s
                FOR UPDATE SKIP LOCKED
            )
            UPDATE stock_sync_state AS s
            SET next_attempt_at = NOW() + INTERVAL '60 seconds',
                updated_at = NOW()
            FROM claimed AS c
            LEFT JOIN marketplace_channels AS mc
              ON mc.tenant_id = c.tenant_id AND mc.id = c.channel_id
            WHERE s.tenant_id = c.tenant_id
              AND s.channel_id = c.channel_id
              AND s.warehouse_id = c.warehouse_id
              AND s.assortment_id = c.assortment_id
            RETURNING
                s.channel_id,
                s.warehouse_id,
                s.assortment_id,
                s.external_sku,
                COALESCE(
                    s.external_warehouse_id, mc.external_warehouse_id
                ) AS external_warehouse_id,
                s.target_qty,
                s.version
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
    if not items:
        return
    wh_ids = [it.warehouse_id for it in items]
    assort_ids = [it.assortment_id for it in items]
    versions = [it.version for it in items]
    await conn.execute(
        """
        UPDATE stock_sync_state AS s
        SET synced_version = GREATEST(s.synced_version, v.version),
            consecutive_failures = 0,
            next_attempt_at = NOW(),
            last_error = NULL,
            updated_at = NOW()
        FROM unnest(%s::uuid[], %s::uuid[], %s::bigint[]) AS v(wh_id, a_id, version)
        WHERE s.tenant_id = %s
          AND s.channel_id = %s
          AND s.warehouse_id = v.wh_id
          AND s.assortment_id = v.a_id
        """,
        (wh_ids, assort_ids, versions, tenant_id, channel_id),
    )


async def mark_sync_cooldown(
    conn: AsyncConnection,
    tenant_id: UUID,
    channel_id: UUID,
    items: Sequence[DirtySyncItem],
    error_message: str,
) -> None:
    """Apply exponential backoff (up to 1h circuit breaker at >=10 failures) on sync error."""
    if not items:
        return
    wh_ids = [it.warehouse_id for it in items]
    assort_ids = [it.assortment_id for it in items]
    await conn.execute(
        """
        UPDATE stock_sync_state AS s
        SET consecutive_failures = s.consecutive_failures + 1,
            next_attempt_at = NOW() + make_interval(
                secs => CASE
                    WHEN s.consecutive_failures + 1 >= 10 THEN 3600
                    ELSE LEAST(3600, 30 * (1 << LEAST(s.consecutive_failures, 7)))
                END
            ),
            last_error = CASE
                WHEN s.consecutive_failures + 1 >= 10
                    THEN 'CIRCUIT_OPEN (1h pause): ' || %s
                ELSE %s
            END,
            updated_at = NOW()
        FROM unnest(%s::uuid[], %s::uuid[]) AS v(wh_id, a_id)
        WHERE s.tenant_id = %s
          AND s.channel_id = %s
          AND s.warehouse_id = v.wh_id
          AND s.assortment_id = v.a_id
        """,
        (error_message, error_message, wh_ids, assort_ids, tenant_id, channel_id),
    )
