"""Transactional webhook dispatcher with immutable requestId, retries, and DLQ replay."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlparse, urlunparse
from uuid import UUID  # noqa: TC003

import orjson
import sqlalchemy as sa
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy.dialects import postgresql

from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

WebhookAction = Literal["CREATE", "UPDATE", "DELETE"]

metadata = sa.MetaData()

webhooks_table = sa.Table(
    "webhooks",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
    sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
    sa.Column("url", sa.Text, nullable=False),
    sa.Column("action", sa.Text, nullable=False),
    sa.Column("entity_type", sa.Text, nullable=False),
    sa.Column("enabled", sa.Boolean, nullable=False),
    sa.Column("secret", sa.Text, nullable=True),
)


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_loopback
        or ip.is_link_local
        or ip.is_private
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _validate_webhook_url_static(url: str) -> tuple[str, str, int]:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Webhook URL must be a valid http or https URL")
    host = parsed.hostname.lower()
    if host in {"localhost", "localhost.localdomain"}:
        raise ValueError("Webhook URL cannot target loopback or private networks")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return cleaned, host, port
    if _is_disallowed_ip(ip):
        raise ValueError("Webhook URL cannot target loopback, link-local, or private IPs")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return cleaned, host, port


async def resolve_webhook_target(url: str) -> tuple[str, str, str, int]:
    """Resolve and pin webhook target IP to prevent TOCTOU DNS-rebinding SSRF.

    Returns `(connect_url_with_ip, original_host, host_header, port)`.
    """
    cleaned, host, port = _validate_webhook_url_static(url)
    parsed = urlparse(cleaned)
    default_port = 443 if parsed.scheme == "https" else 80
    host_header = host if port == default_port else f"{host}:{port}"

    pinned_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        ip = ipaddress.ip_address(host)
        if _is_disallowed_ip(ip):
            raise ValueError("Webhook URL cannot target loopback, link-local, or private IPs")
        pinned_ip = ip
    except ValueError as exc:
        if "cannot target" in str(exc):
            raise
        infos = await asyncio.to_thread(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
        for info in infos:
            addr_raw = str(info[4][0]).split("%", 1)[0]
            resolved_ip = ipaddress.ip_address(addr_raw)
            if _is_disallowed_ip(resolved_ip):
                raise ValueError(
                    f"Webhook hostname {host!r} resolves to disallowed IP {resolved_ip}"
                ) from None
            if pinned_ip is None:
                pinned_ip = resolved_ip
        if pinned_ip is None:
            raise ValueError(f"Webhook hostname {host!r} did not resolve to any IP") from None

    ip_lit = f"[{pinned_ip}]" if isinstance(pinned_ip, ipaddress.IPv6Address) else str(pinned_ip)
    netloc = f"{ip_lit}:{port}"
    connect_url = urlunparse(
        (parsed.scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment)
    )
    return connect_url, host, host_header, port


async def validate_webhook_target_ip(url: str, *, resolve_dns: bool = False) -> str:
    """Validate webhook URL and optionally resolve DNS to block SSRF / DNS rebinding."""
    cleaned, _, _ = _validate_webhook_url_static(url)
    if not resolve_dns:
        return cleaned
    await resolve_webhook_target(cleaned)
    return cleaned


class WebhookCreate(BaseModel):
    url: str
    action: WebhookAction
    entity_type: str
    secret: str | None = None

    @field_validator("url")
    @classmethod
    def validate_webhook_url(cls, value: str) -> str:
        cleaned, _, _ = _validate_webhook_url_static(value)
        return cleaned


class WebhookRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    url: str
    action: WebhookAction
    entity_type: str
    enabled: bool


async def create_webhook(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: WebhookCreate,
) -> WebhookRead:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(webhooks_table)
            .values(
                id=uuid7(),
                tenant_id=tenant_id,
                url=payload.url,
                action=payload.action,
                entity_type=payload.entity_type,
                enabled=True,
                secret=payload.secret,
            )
            .returning(*webhooks_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
        assert row is not None
        return WebhookRead.model_validate(row)


async def list_webhooks(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> list[WebhookRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.select(webhooks_table)
            .where(webhooks_table.c.tenant_id == tenant_id)
            .order_by(webhooks_table.c.id)
        )
        return [WebhookRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]


async def enqueue_webhook_deliveries(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    entity_type: str,
    entity_id: UUID,
    action: WebhookAction,
    payload: dict[str, Any],
    disable_webhooks: bool = False,
) -> list[UUID]:
    """Transactionally create delivery records and enqueue Procrastinate jobs on `conn`."""
    if disable_webhooks:
        return []

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id FROM webhooks
            WHERE tenant_id = %s
              AND entity_type = %s
              AND action = %s
              AND enabled = TRUE
            """,
            (tenant_id, entity_type, action),
        )
        hooks = await cur.fetchall()

    safe_payload = orjson.loads(orjson.dumps(payload, default=str))
    delivery_ids: list[UUID] = []
    for h in hooks:
        delivery_id = uuid7()
        request_id = uuid7()
        await conn.execute(
            """
            INSERT INTO webhook_deliveries (
                id, tenant_id, webhook_id, request_id, entity_type, entity_id,
                payload, attempt, status
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'PENDING')
            """,
            (
                delivery_id,
                tenant_id,
                h["id"],
                request_id,
                entity_type,
                entity_id,
                Jsonb(safe_payload),
            ),
        )
        await enqueue_task(
            conn,
            queue_name="webhooks",
            task_name="integrations.deliver_webhook",
            args={
                "tenant_id": str(tenant_id),
                "delivery_id": str(delivery_id),
            },
        )
        delivery_ids.append(delivery_id)
    return delivery_ids


async def enqueue_stock_webhook_deliveries(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_ids: Sequence[UUID],
    base_url: str = "",
    disable_webhooks: bool = False,
) -> list[UUID]:
    """Enqueue Remap 1.2 `webhookstock` deliveries on stock balance changes."""
    if disable_webhooks or not assortment_ids:
        return []

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id FROM webhooks
            WHERE tenant_id = %s
              AND entity_type = 'webhookstock'
              AND enabled = TRUE
            """,
            (tenant_id,),
        )
        hooks = await cur.fetchall()
    if not hooks:
        return []

    payload = {
        "reportUrl": f"{base_url}/api/remap/1.2/report/stock/all?warehouseId={warehouse_id}",
        "stockType": "stock",
        "warehouseId": str(warehouse_id),
        "assortmentIds": [str(a) for a in assortment_ids],
    }
    safe_payload = orjson.loads(orjson.dumps(payload, default=str))
    delivery_ids: list[UUID] = []
    for h in hooks:
        delivery_id = uuid7()
        request_id = uuid7()
        await conn.execute(
            """
            INSERT INTO webhook_deliveries (
                id, tenant_id, webhook_id, request_id, entity_type, entity_id,
                payload, attempt, status
            ) VALUES (%s, %s, %s, %s, 'webhookstock', %s, %s, 1, 'PENDING')
            """,
            (delivery_id, tenant_id, h["id"], request_id, warehouse_id, Jsonb(safe_payload)),
        )
        await enqueue_task(
            conn,
            queue_name="webhooks",
            task_name="integrations.deliver_webhook",
            args={"tenant_id": str(tenant_id), "delivery_id": str(delivery_id)},
        )
        delivery_ids.append(delivery_id)
    return delivery_ids


async def record_delivery_failure_to_dlq(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    delivery_id: UUID,
    error_message: str,
) -> UUID | None:
    """Move a failed webhook delivery into `webhook_dlq` preserving `request_id`."""
    dlq_id = uuid7()
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            UPDATE webhook_deliveries
            SET status = 'DLQ', last_error = %s
            WHERE tenant_id = %s AND id = %s
            RETURNING webhook_id, request_id, payload
            """,
            (error_message, tenant_id, delivery_id),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        await conn.execute(
            """
            INSERT INTO webhook_dlq (
                id, tenant_id, delivery_id, webhook_id, request_id, payload, last_error
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                dlq_id,
                tenant_id,
                delivery_id,
                row["webhook_id"],
                row["request_id"],
                Jsonb(row["payload"]),
                error_message,
            ),
        )
    return dlq_id


async def replay_dlq_entry(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    dlq_id: UUID,
) -> UUID | None:
    """Manually replay a DLQ entry preserving its original `request_id`."""
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            UPDATE webhook_dlq
            SET replayed_at = NOW()
            WHERE tenant_id = %s AND id = %s
            RETURNING delivery_id
            """,
            (tenant_id, dlq_id),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        delivery_id: UUID = row["delivery_id"]
        await conn.execute(
            """
            UPDATE webhook_deliveries
            SET status = 'PENDING', attempt = 1, last_error = NULL
            WHERE tenant_id = %s AND id = %s
            """,
            (tenant_id, delivery_id),
        )
        await enqueue_task(
            conn,
            queue_name="webhooks",
            task_name="integrations.deliver_webhook",
            args={"tenant_id": str(tenant_id), "delivery_id": str(delivery_id)},
        )
    return delivery_id
