"""Background tasks registered with Procrastinate."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
from psycopg.rows import dict_row

from bormosklad.core.config import get_settings
from bormosklad.core.crypto import decrypt_credentials
from bormosklad.core.db import create_db_pool, tenant_tx
from bormosklad.core.money import Qty
from bormosklad.core.observability import metrics_registry
from bormosklad.core.outbox import enqueue_task
from bormosklad.modules.catalog.currencies_discounts import sync_cbr_rates
from bormosklad.modules.costing.checkpoints import generate_monthly_checkpoint, month_start_utc
from bormosklad.modules.costing.replay import replay_sku_from_checkpoint
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.integrations.marketplaces.adapters import (
    MarketplaceAdapter,
    OzonHttpAdapter,
    WildberriesHttpAdapter,
    YandexMarketHttpAdapter,
    reconcile_channel,
    sync_channel_batch,
)
from bormosklad.modules.integrations.webhooks import (
    WebhookAction,
    enqueue_webhook_deliveries,
    record_delivery_failure_to_dlq,
    resolve_webhook_target,
)
from bormosklad.modules.inventory.repository import lock_stock_balances
from bormosklad.modules.reporting.olap import ClickHouseTier3Exporter, build_olap_profit_mart
from bormosklad.services.bridge_sync import (
    auto_link_catalog_skus_in_tx,
    fetch_peer_catalog_cards_with_pool,
    maybe_enqueue_bridge_sku_sync,
    push_bridge_cogs_with_pool,
    push_bridge_opex_with_pool,
)
from bormosklad.services.posting import create_document_in_tx
from bormosklad.workers.app import worker_app

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)

_worker_pool: AsyncConnectionPool[AsyncConnection] | None = None
_pool_lock = asyncio.Lock()


async def get_worker_pool() -> AsyncConnectionPool[AsyncConnection]:
    """Return a lazily initialized, reusable worker AsyncConnectionPool."""
    global _worker_pool
    if _worker_pool is not None:
        return _worker_pool
    async with _pool_lock:
        if _worker_pool is None:
            settings = get_settings()
            pool = create_db_pool(
                settings.database_url,
                min_size=1,
                max_size=8,
                prepare_threshold=settings.db_prepare_threshold,
            )
            await pool.open()
            _worker_pool = pool
    return _worker_pool


async def close_worker_pool() -> None:
    """Close the shared worker pool on shutdown."""
    global _worker_pool
    async with _pool_lock:
        if _worker_pool is not None:
            await _worker_pool.close()
            _worker_pool = None


@worker_app.task(name="costing.repost_sku", queue="costing")
async def repost_sku(
    tenant_id: str,
    warehouse_id: str,
    assortment_id: str,
    recalc_from: str | None = None,
    cascade_depth: int = 0,
) -> int:
    """Async FIFO/AVCO/FEFO backdated replay task."""
    t_id = UUID(tenant_id)
    w_id = UUID(warehouse_id)
    a_id = UUID(assortment_id)
    pool = await get_worker_pool()
    t0 = time.monotonic_ns()
    async with tenant_tx(pool, t_id) as conn:
        await lock_stock_balances(conn, t_id, [(w_id, a_id)])
        if recalc_from is not None:
            mom = datetime.fromisoformat(recalc_from)
            await conn.execute(
                """
                UPDATE stock_balances
                SET recalc_from = COALESCE(LEAST(recalc_from, %s), %s),
                    recalc_version = recalc_version + 1
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                """,
                (mom, mom, t_id, w_id, a_id),
            )
            from bormosklad.modules.costing.repository import mark_checkpoints_dirty_from

            await mark_checkpoints_dirty_from(conn, t_id, w_id, a_id, mom)
        replayed = 0
        for _attempt in range(3):
            replayed += await replay_sku_from_checkpoint(
                conn,
                tenant_id=t_id,
                warehouse_id=w_id,
                assortment_id=a_id,
                cascade_depth=cascade_depth,
            )
            cur_chk = await conn.execute(
                """
                SELECT recalc_from
                FROM stock_balances
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                """,
                (t_id, w_id, a_id),
            )
            chk_row = await cur_chk.fetchone()
            if chk_row is None or chk_row[0] is None:
                break
        await maybe_enqueue_bridge_sku_sync(conn, t_id, [a_id])
    metrics_registry.observe_repost_sku_ms(max(1, (time.monotonic_ns() - t0) // 1_000_000))
    metrics_registry.inc_worker_task("costing.repost_sku", "ok")
    return replayed


@worker_app.task(name="integrations.deliver_webhook", queue="webhooks")
async def deliver_webhook(
    tenant_id: str,
    delivery_id: str,
    *,
    pool: AsyncConnectionPool[AsyncConnection] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Deliver a queued webhook with immutable requestId, SSRF DNS check, HMAC, and DLQ."""
    t_id = UUID(tenant_id)
    d_id = UUID(delivery_id)
    active_pool = pool if pool is not None else await get_worker_pool()

    async with tenant_tx(active_pool, t_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            UPDATE webhook_deliveries AS wd
            SET status = 'IN_PROGRESS',
                lease_until = NOW() + INTERVAL '5 minutes'
            FROM webhooks AS w
            WHERE wd.tenant_id = %s
              AND wd.id = %s
              AND wd.status = 'PENDING'
              AND w.tenant_id = wd.tenant_id
              AND w.id = wd.webhook_id
            RETURNING wd.id, wd.request_id, wd.payload, wd.attempt, wd.status,
                      w.url, w.secret
            """,
            (t_id, d_id),
        )
        row = await cur.fetchone()
        if row is None:
            await cur.execute(
                "SELECT status FROM webhook_deliveries WHERE tenant_id = %s AND id = %s",
                (t_id, d_id),
            )
            existing = await cur.fetchone()
            return "MISSING" if existing is None else str(existing["status"])

    url = str(row["url"])
    secret: str | None = str(row["secret"]) if row["secret"] is not None else None
    request_id = str(row["request_id"])
    attempt = int(row["attempt"])
    body_bytes = json.dumps(row["payload"], separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )

    err_msg: str | None = None
    delivered = False
    try:
        connect_url, original_host, host_header, _port = await resolve_webhook_target(url)
        headers: dict[str, str] = {"Content-Type": "application/json", "Host": host_header}
        if secret:
            sig = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
            headers["X-BormoSklad-Signature"] = sig
        extensions = {"sni_hostname": original_host} if connect_url.startswith("https://") else None

        async with httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=False,
            transport=transport,
        ) as client:
            resp = await client.post(
                connect_url,
                params={"requestId": request_id},
                content=body_bytes,
                headers=headers,
                extensions=extensions,
            )
        if 200 <= resp.status_code < 300:
            delivered = True
        else:
            err_msg = f"HTTP {resp.status_code}"
    except (ValueError, httpx.HTTPError) as exc:
        err_msg = str(exc) or exc.__class__.__name__

    if delivered:
        async with tenant_tx(active_pool, t_id) as conn:
            await conn.execute(
                """
                UPDATE webhook_deliveries
                SET status = 'DELIVERED', last_error = NULL
                WHERE tenant_id = %s AND id = %s
                """,
                (t_id, d_id),
            )
        return "DELIVERED"

    final_err = err_msg or "Unknown webhook delivery error"
    if attempt >= 5:
        await record_delivery_failure_to_dlq(active_pool, t_id, d_id, final_err)
        return "DLQ"

    next_retry_at = datetime.now(UTC) + timedelta(seconds=min(300, 5 * (2 ** max(0, attempt - 1))))
    async with tenant_tx(active_pool, t_id) as conn:
        await conn.execute(
            """
            UPDATE webhook_deliveries
            SET status = 'PENDING', attempt = attempt + 1, last_error = %s
            WHERE tenant_id = %s AND id = %s
            """,
            (final_err, t_id, d_id),
        )
        await enqueue_task(
            conn,
            queue_name="webhooks",
            task_name="integrations.deliver_webhook",
            args={"tenant_id": str(t_id), "delivery_id": str(d_id)},
            scheduled_at=next_retry_at,
        )
    metrics_registry.inc_worker_task("integrations.deliver_webhook", "error")
    return "RETRY"


@worker_app.task(name="integrations.dispatch_scenario_webhook", queue="webhooks")
async def dispatch_scenario_webhook(
    tenant_id: str,
    entity_type: str,
    entity_id: str,
    action: WebhookAction,
    payload: dict[str, Any],
) -> int:
    """Enqueue matching webhook deliveries from an automation scenario via transactional outbox."""
    t_id = UUID(tenant_id)
    e_id = UUID(entity_id)
    pool = await get_worker_pool()
    async with tenant_tx(pool, t_id) as conn:
        ids = await enqueue_webhook_deliveries(
            conn,
            tenant_id=t_id,
            entity_type=entity_type,
            entity_id=e_id,
            action=action,
            payload=payload,
        )
    return len(ids)


@worker_app.task(name="costing.generate_monthly_checkpoints", queue="costing")
async def generate_monthly_checkpoints_task(
    tenant_id: str,
    checkpoint_month: str | None = None,
) -> int:
    """Generate monthly cost checkpoints for all active SKUs of a tenant."""
    t_id = UUID(tenant_id)
    target_month = (
        date.fromisoformat(checkpoint_month)
        if checkpoint_month
        else month_start_utc(datetime.now(UTC).date())
    )
    pool = await get_worker_pool()
    async with tenant_tx(pool, t_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT warehouse_id, assortment_id FROM stock_balances WHERE tenant_id = %s",
            (t_id,),
        )
        pairs = await cur.fetchall()
    for pair in pairs:
        async with tenant_tx(pool, t_id) as conn:
            await generate_monthly_checkpoint(
                conn,
                tenant_id=t_id,
                warehouse_id=pair["warehouse_id"],
                assortment_id=pair["assortment_id"],
                checkpoint_month=target_month,
            )
    return len(pairs)


def _build_adapter_for_channel(row: dict[str, Any]) -> MarketplaceAdapter:
    provider = str(row["provider"])
    creds = decrypt_credentials(row.get("credentials_json"))
    if provider == "ozon":
        return OzonHttpAdapter(
            client_id=str(creds.get("client_id", "")),
            api_key=str(creds.get("api_key", "")),
        )
    if provider == "wildberries":
        return WildberriesHttpAdapter(
            api_token=str(creds.get("api_token", "")),
            warehouse_id=str(row.get("external_warehouse_id") or creds.get("warehouse_id", "")),
        )
    if provider == "yandex_market":
        return YandexMarketHttpAdapter(
            oauth_token=str(creds.get("oauth_token", "")),
            campaign_id=str(creds.get("campaign_id", "")),
        )
    raise ValueError(f"Unsupported marketplace provider: {provider}")


@worker_app.task(name="integrations.sync_marketplace_channel", queue="marketplaces")
async def sync_marketplace_channel_task(tenant_id: str, channel_id: str) -> int:
    """Sync dirty stock items for a marketplace channel."""
    t_id = UUID(tenant_id)
    c_id = UUID(channel_id)
    pool = await get_worker_pool()
    async with tenant_tx(pool, t_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT provider, credentials_json, external_warehouse_id, enabled
            FROM marketplace_channels
            WHERE tenant_id = %s AND id = %s
            """,
            (t_id, c_id),
        )
        row = await cur.fetchone()
    if row is None or not bool(row["enabled"]):
        return 0
    adapter = _build_adapter_for_channel(row)
    try:
        synced = await sync_channel_batch(pool, t_id, c_id, adapter)
    except Exception:
        metrics_registry.inc_worker_task("integrations.sync_marketplace_channel", "error")
        raise
    metrics_registry.inc_worker_task("integrations.sync_marketplace_channel", "ok")
    return synced


@worker_app.task(name="integrations.reconcile_marketplace_channel", queue="marketplaces")
async def reconcile_marketplace_channel_task(tenant_id: str, channel_id: str) -> int:
    """Reconcile remote marketplace stock against local target_qty."""
    t_id = UUID(tenant_id)
    c_id = UUID(channel_id)
    pool = await get_worker_pool()
    async with tenant_tx(pool, t_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT provider, credentials_json, external_warehouse_id, enabled
            FROM marketplace_channels
            WHERE tenant_id = %s AND id = %s
            """,
            (t_id, c_id),
        )
        row = await cur.fetchone()
    if row is None or not bool(row["enabled"]):
        return 0
    adapter = _build_adapter_for_channel(row)
    return await reconcile_channel(pool, t_id, c_id, adapter)


@worker_app.periodic(cron="*/5 * * * *")
@worker_app.task(name="integrations.reap_stale_webhook_deliveries", queue="webhooks")
async def reap_stale_webhook_deliveries(timestamp: int = 0) -> int:  # noqa: ARG001
    """Reset stuck IN_PROGRESS webhook deliveries whose lease expired and re-enqueue."""
    pool = await get_worker_pool()
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT id FROM tenants")
        t_ids = [UUID(str(r[0])) for r in await cur.fetchall()]
    reaped = 0
    for t_id in t_ids:
        try:
            async with tenant_tx(pool, t_id) as conn:
                cur = await conn.execute(
                    """
                    UPDATE webhook_deliveries
                    SET status = 'PENDING', lease_until = NULL
                    WHERE tenant_id = %s
                      AND status = 'IN_PROGRESS'
                      AND lease_until IS NOT NULL
                      AND lease_until <= NOW()
                    RETURNING id
                    """,
                    (t_id,),
                )
                rows = await cur.fetchall()
                for (did,) in rows:
                    await enqueue_task(
                        conn,
                        queue_name="webhooks",
                        task_name="integrations.deliver_webhook",
                        args={"tenant_id": str(t_id), "delivery_id": str(did)},
                        queueing_lock=f"webhook_dlv:{t_id}:{did}",
                    )
                    reaped += 1
        except Exception:
            logger.exception("Failed reaping stale webhooks for tenant %s", t_id)
            metrics_registry.inc_worker_task("integrations.reap_stale_webhook_deliveries", "error")
    metrics_registry.inc_worker_task("integrations.reap_stale_webhook_deliveries", "ok")
    return reaped


@worker_app.periodic(cron="*/30 * * * *")
@worker_app.task(name="iam.cleanup_expired_tokens", queue="default")
async def cleanup_expired_tokens_task(
    timestamp: int = 0,  # noqa: ARG001
    tenant_id: str | None = None,
) -> int:
    """Purge expired JTI nonces, context keys, and revoked/active Remap tokens."""
    pool = await get_worker_pool()
    deleted = 0
    if tenant_id is not None:
        t_ids = [UUID(tenant_id)]
    else:
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("SELECT id FROM tenants")
            t_ids = [r[0] for r in await cur.fetchall()]
    for t_id in t_ids:
        try:
            async with tenant_tx(pool, t_id) as conn:
                for tbl in ("revoked_tokens", "active_remap_tokens", "vendor_context_keys"):
                    res = await conn.execute(f"DELETE FROM {tbl} WHERE expires_at <= NOW()")  # noqa: S608
                    deleted += res.rowcount
        except Exception:
            logger.exception("Failed cleanup_expired_tokens for tenant %s", t_id)
    async with pool.connection() as conn, conn.transaction():
        res = await conn.execute("DELETE FROM vendor_jti_nonces WHERE expires_at <= NOW()")
        deleted += res.rowcount
        res_rl = await conn.execute("DELETE FROM rate_limit_buckets WHERE expires_at <= NOW()")
        deleted += res_rl.rowcount
    return deleted


@worker_app.periodic(cron="15 * * * *")
@worker_app.task(name="integrations.reconcile_all_marketplaces", queue="marketplaces")
async def periodic_reconcile_all_marketplaces(timestamp: int = 0) -> int:  # noqa: ARG001
    """Hourly reconciliation fan-out across all tenants' enabled marketplace channels."""
    pool = await get_worker_pool()
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT id FROM tenants")
        t_ids = [r[0] for r in await cur.fetchall()]
    enqueued = 0
    for t_id in t_ids:
        try:
            async with tenant_tx(pool, t_id) as conn, conn.cursor() as cur:
                await cur.execute(
                    "SELECT id FROM marketplace_channels WHERE tenant_id = %s AND enabled = TRUE",
                    (t_id,),
                )
                ch_ids = [r[0] for r in await cur.fetchall()]
                for ch_id in ch_ids:
                    await enqueue_task(
                        conn,
                        queue_name="marketplaces",
                        task_name="integrations.reconcile_marketplace_channel",
                        args={"tenant_id": str(t_id), "channel_id": str(ch_id)},
                        queueing_lock=f"q:mp_reconcile:{t_id}:{ch_id}",
                    )
                    enqueued += 1
        except Exception:
            logger.exception("Failed periodic_reconcile_all_marketplaces for tenant %s", t_id)
    return enqueued


@worker_app.periodic(cron="5 0 1 * *")
@worker_app.task(name="costing.periodic_monthly_checkpoints", queue="costing")
async def periodic_monthly_checkpoints(timestamp: int = 0) -> int:  # noqa: ARG001
    """Monthly checkpoint fan-out on the 1st of each month (UTC)."""
    pool = await get_worker_pool()
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT id FROM tenants")
        t_ids = [r[0] for r in await cur.fetchall()]
    for t_id in t_ids:
        try:
            async with tenant_tx(pool, t_id) as conn:
                await enqueue_task(
                    conn,
                    queue_name="costing",
                    task_name="costing.generate_monthly_checkpoints",
                    args={"tenant_id": str(t_id)},
                    queueing_lock=f"q:checkpoints:{t_id}",
                )
        except Exception:
            logger.exception("Failed periodic_monthly_checkpoints for tenant %s", t_id)
    return len(t_ids)


@worker_app.periodic(cron="0 2 1 * *")
@worker_app.task(name="ops.ensure_future_partitions", queue="default")
async def ensure_future_partitions_task(
    timestamp: int = 0,  # noqa: ARG001
    months_ahead: int = 3,
    pool: AsyncConnectionPool[AsyncConnection] | None = None,
) -> int:
    """Create monthly partitions for stock_ledger and audit_events via SECURITY DEFINER."""
    active_pool = pool if pool is not None else await get_worker_pool()
    async with active_pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "SELECT public.fn_ensure_future_partitions(%s)",
            (months_ahead,),
        )
        row = await cur.fetchone()
        return int(row[0]) if row is not None else 0


async def sync_marketplace_orders_with_adapter(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    channel_id: UUID,
    adapter: MarketplaceAdapter,
    *,
    organization_id: UUID,
    warehouse_id: UUID,
) -> int:
    """Fetch new marketplace orders and idempotently create reserved customerorder docs."""
    orders = await adapter.fetch_new_orders()
    if not orders:
        return 0
    ext_skus = list({ln.external_sku for o in orders for ln in o.lines if ln.external_sku})
    created = 0
    async with tenant_tx(pool, tenant_id) as conn:
        sku_map: dict[str, UUID] = {}
        if ext_skus:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    """
                    SELECT external_sku, assortment_id
                    FROM stock_sync_state
                    WHERE tenant_id = %s AND channel_id = %s AND external_sku = ANY(%s)
                    """,
                    (tenant_id, channel_id, ext_skus),
                )
                sku_map = {str(r["external_sku"]): r["assortment_id"] for r in await cur.fetchall()}
        for o in orders:
            lines = [
                DocumentLineCreate(
                    assortment_id=sku_map[ln.external_sku],
                    quantity=Qty(ln.quantity),
                    price_minor=ln.price_minor,
                    reserve_qty=Qty(ln.quantity),
                )
                for ln in o.lines
                if ln.external_sku in sku_map
            ]
            if not lines:
                continue
            s_id = uuid5(NAMESPACE_URL, f"mp-order:{channel_id}:{o.external_order_id}")
            await create_document_in_tx(
                conn,
                tenant_id,
                DocumentCreate(
                    doc_type="customerorder",
                    doc_number=o.doc_number,
                    applicable=True,
                    organization_id=organization_id,
                    warehouse_id=warehouse_id,
                    sync_id=s_id,
                    positions=lines,
                ),
            )
            created += 1
    return created


@worker_app.task(name="integrations.sync_marketplace_orders", queue="marketplaces")
async def sync_marketplace_orders_task(
    tenant_id: str,
    channel_id: str,
    organization_id: str,
    warehouse_id: str,
) -> int:
    """Procrastinate task to pull new orders from a marketplace channel."""
    t_id = UUID(tenant_id)
    c_id = UUID(channel_id)
    pool = await get_worker_pool()
    async with tenant_tx(pool, t_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT provider, credentials_json, external_warehouse_id, enabled
            FROM marketplace_channels
            WHERE tenant_id = %s AND id = %s
            """,
            (t_id, c_id),
        )
        row = await cur.fetchone()
    if row is None or not bool(row["enabled"]):
        return 0
    adapter = _build_adapter_for_channel(row)
    return await sync_marketplace_orders_with_adapter(
        pool,
        t_id,
        c_id,
        adapter,
        organization_id=UUID(organization_id),
        warehouse_id=UUID(warehouse_id),
    )


@worker_app.periodic(cron="30 2 * * *")
@worker_app.task(name="reporting.export_olap_profit_tier3", queue="default")
async def export_olap_profit_tier3_task(
    timestamp: int = 0,  # noqa: ARG001
    pool: AsyncConnectionPool[AsyncConnection] | None = None,
) -> int:
    """Periodic ClickHouse Tier 3 OLAP profit mart export when CLICKHOUSE_URL is configured."""
    settings = get_settings()
    if not settings.clickhouse_url:
        return 0
    active_pool = pool if pool is not None else await get_worker_pool()
    async with active_pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT id FROM tenants")
        t_ids = [r[0] for r in await cur.fetchall()]
    end = datetime.now(UTC)
    start = end - timedelta(days=31)
    exported = 0
    async with ClickHouseTier3Exporter(
        settings.clickhouse_url,
        user=settings.clickhouse_user,
        password=settings.clickhouse_password,
    ) as exporter:
        for t_id in t_ids:
            try:
                rows = await build_olap_profit_mart(active_pool, t_id, start, end)
                if rows:
                    payload = [{"tenant_id": str(t_id), **r} for r in rows]
                    exported += await exporter.export_rows("olap_profit_mart", payload)
            except Exception:
                logger.exception("Failed OLAP Tier 3 export for tenant %s", t_id)
    return exported


@worker_app.task(name="iam.execute_async_task", queue="default")
async def execute_async_task(
    tenant_id: str,
    task_id: str,
    pool: AsyncConnectionPool[AsyncConnection] | None = None,
) -> str:
    """Execute an async_tasks job, transitioning PENDING -> RUNNING -> DONE/ERROR."""
    t_id = UUID(tenant_id)
    a_id = UUID(task_id)
    active_pool = pool if pool is not None else await get_worker_pool()
    async with tenant_tx(active_pool, t_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            UPDATE async_tasks
            SET status = 'RUNNING', updated_at = NOW()
            WHERE tenant_id = %s AND id = %s AND status = 'PENDING'
            RETURNING id, task_type
            """,
            (t_id, a_id),
        )
        row = await cur.fetchone()
    if row is None:
        return "SKIPPED"

    try:
        task_type = str(row["task_type"])
        if task_type == "olap_profit":
            end = datetime.now(UTC)
            await build_olap_profit_mart(active_pool, t_id, end - timedelta(days=30), end)
        result_url = f"/api/v2/reporting/olap/profit?task_id={a_id}"
        async with tenant_tx(active_pool, t_id) as conn:
            await conn.execute(
                """
                UPDATE async_tasks
                SET status = 'DONE', result_url = %s, updated_at = NOW()
                WHERE tenant_id = %s AND id = %s
                """,
                (result_url, t_id, a_id),
            )
        return "DONE"
    except Exception as exc:
        async with tenant_tx(active_pool, t_id) as conn:
            await conn.execute(
                """
                UPDATE async_tasks
                SET status = 'ERROR', error_message = %s, updated_at = NOW()
                WHERE tenant_id = %s AND id = %s
                """,
                (str(exc), t_id, a_id),
            )
        metrics_registry.inc_worker_task("ops.execute_async_task", "error")
        return "ERROR"


@worker_app.task(name="catalog.sync_tenant_cbr_rates", queue="default")
async def sync_tenant_cbr_rates_task(tenant_id: str, xml_b64: str) -> int:
    """Per-tenant CBR FX sync task fanned out from periodic scheduler."""
    import base64

    active_pool = await get_worker_pool()
    updated = await sync_cbr_rates(active_pool, UUID(tenant_id), base64.b64decode(xml_b64))
    return len(updated)


@worker_app.periodic(cron="0 6 * * *")
@worker_app.task(name="catalog.sync_all_tenants_cbr_rates", queue="default")
async def periodic_sync_all_tenants_cbr_rates(timestamp: int = 0) -> int:  # noqa: ARG001
    """Fetch CBR daily FX XML once and fan out per-tenant sync tasks."""
    import base64

    active_pool = await get_worker_pool()
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
        resp = await client.get("https://www.cbr.ru/scripts/XML_daily.asp")
        resp.raise_for_status()
        xml_b64 = base64.b64encode(resp.content).decode("ascii")
    async with active_pool.connection() as conn:
        rows = await (await conn.execute("SELECT id FROM tenants")).fetchall()
    enqueued = 0
    for (t_id,) in rows:
        try:
            async with tenant_tx(active_pool, UUID(str(t_id))) as conn:
                await enqueue_task(
                    conn,
                    queue_name="default",
                    task_name="catalog.sync_tenant_cbr_rates",
                    args={"tenant_id": str(t_id), "xml_b64": xml_b64},
                    queueing_lock=f"q:cbr_sync:{t_id}",
                )
            enqueued += 1
        except Exception:
            logger.exception("Failed CBR FX fan-out for tenant %s", t_id)
    return enqueued


@worker_app.task(name="integrations.bridge_push_cogs", queue="integrations")
async def bridge_push_cogs(
    tenant_id: str,
    assortment_ids: list[str] | None = None,
    *,
    pool: AsyncConnectionPool[AsyncConnection] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Push updated FIFO/AVCO & replacement COGS to BormoStats (HTTP outside PG tx)."""
    t_id = UUID(tenant_id)
    a_ids = [UUID(aid) for aid in assortment_ids] if assortment_ids else None
    active_pool = pool if pool is not None else await get_worker_pool()
    count, pushed = await push_bridge_cogs_with_pool(
        active_pool,
        t_id,
        assortment_ids=a_ids,
        transport=transport,
        raise_on_error=True,
    )
    return {"items": count, "pushed": pushed}


@worker_app.task(name="integrations.bridge_push_opex", queue="integrations")
async def bridge_push_opex(
    tenant_id: str,
    payment_ids: list[str] | None = None,
    *,
    pool: AsyncConnectionPool[AsyncConnection] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Push OPEX payments to BormoStats P&L (HTTP outside PG tx)."""
    t_id = UUID(tenant_id)
    p_ids = [UUID(pid) for pid in payment_ids] if payment_ids else None
    active_pool = pool if pool is not None else await get_worker_pool()
    count, pushed = await push_bridge_opex_with_pool(
        active_pool,
        t_id,
        payment_ids=p_ids,
        transport=transport,
        raise_on_error=True,
    )
    return {"items": count, "pushed": pushed}


@worker_app.task(name="integrations.bridge_initial_reconcile", queue="integrations")
async def bridge_initial_reconcile(
    tenant_id: str,
    *,
    pool: AsyncConnectionPool[AsyncConnection] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Run initial catalog auto-linking, COGS push, and OPEX push after 1-Click Link."""
    t_id = UUID(tenant_id)
    active_pool = pool if pool is not None else await get_worker_pool()
    peer_cards = await fetch_peer_catalog_cards_with_pool(active_pool, t_id, transport=transport)
    async with tenant_tx(active_pool, t_id) as conn:
        linked = await auto_link_catalog_skus_in_tx(conn, t_id, peer_cards=peer_cards or None)
    cogs_cnt, cogs_pushed = await push_bridge_cogs_with_pool(active_pool, t_id, transport=transport)
    opex_cnt, opex_pushed = await push_bridge_opex_with_pool(active_pool, t_id, transport=transport)
    return {
        "linked_skus": linked,
        "cogs_items": cogs_cnt,
        "cogs_pushed": cogs_pushed,
        "opex_items": opex_cnt,
        "opex_pushed": opex_pushed,
    }
