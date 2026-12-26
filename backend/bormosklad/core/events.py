"""Per-worker PostgreSQL LISTEN/NOTIFY fan-out and stateless HMAC+PG-nonce SSE tickets."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import logging
import secrets
import time
from typing import TYPE_CHECKING, Any, cast

import orjson

from bormosklad.core.config import get_settings
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _sign_ticket_payload(payload_b64: str) -> str:
    secret = get_settings().secret_key.encode("utf-8")
    digest = hmac.new(secret, payload_b64.encode("ascii"), hashlib.sha256).digest()
    return _b64u_encode(digest)


class EventBroadcaster:
    """Fan-out PostgreSQL NOTIFY payloads to tenant-isolated asyncio queues."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self._tickets: dict[str, tuple[str, float]] = {}

    def subscribe(self, tenant_id: UUID | str) -> asyncio.Queue[dict[str, Any]]:
        key = str(tenant_id)
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)
        self._subscribers.setdefault(key, set()).add(q)
        return q

    def unsubscribe(self, tenant_id: UUID | str, q: asyncio.Queue[dict[str, Any]]) -> None:
        key = str(tenant_id)
        subs = self._subscribers.get(key)
        if subs is None:
            return
        subs.discard(q)
        if not subs:
            del self._subscribers[key]

    def publish(self, raw_payload: str) -> int:
        try:
            data = orjson.loads(raw_payload)
        except Exception:
            return 0
        if not isinstance(data, dict):
            return 0
        payload_dict = cast("dict[str, Any]", data)
        tid = payload_dict.get("tenant_id")
        if not tid:
            return 0
        subs = self._subscribers.get(str(tid))
        if not subs:
            return 0
        delivered = 0
        for q in list(subs):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(payload_dict)
                delivered += 1
        return delivered

    def issue_ticket(self, tenant_id: UUID | str, *, ttl_seconds: int = 60) -> str:
        """Issue a stateless HMAC-signed single-use SSE ticket with a unique jti."""
        exp = int(time.time()) + ttl_seconds
        payload = {"tid": str(tenant_id), "jti": f"sse:{uuid7()}", "exp": exp}
        payload_b64 = _b64u_encode(orjson.dumps(payload))
        sig_b64 = _sign_ticket_payload(payload_b64)
        return f"{payload_b64}.{sig_b64}"

    async def consume_ticket_db(
        self,
        pool: AsyncConnectionPool[AsyncConnection],
        ticket: str,
    ) -> str | None:
        """Verify HMAC signature, expiration, and single-use jti via PG `vendor_jti_nonces`."""
        parts = ticket.split(".")
        if len(parts) != 2:
            return None
        payload_b64, sig_b64 = parts
        expected_sig = _sign_ticket_payload(payload_b64)
        if not hmac.compare_digest(sig_b64, expected_sig):
            return None
        try:
            data = orjson.loads(_b64u_decode(payload_b64))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        payload_dict = cast("dict[str, Any]", data)
        tid = payload_dict.get("tid")
        jti = payload_dict.get("jti")
        exp = payload_dict.get("exp")
        if (
            not isinstance(tid, str)
            or not isinstance(jti, str)
            or not isinstance(exp, int)
            or exp <= int(time.time())
        ):
            return None
        async with pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                """
                INSERT INTO vendor_jti_nonces (jti, expires_at)
                VALUES (%s, to_timestamp(%s))
                ON CONFLICT (jti) DO NOTHING
                RETURNING jti
                """,
                (jti, exp),
            )
            if await cur.fetchone() is None:
                return None
        return tid

    def consume_ticket(self, ticket: str) -> str | None:
        """Legacy in-memory ticket consumer (kept only for unit tests without DB)."""
        entry = self._tickets.pop(ticket, None)
        if entry is None:
            return None
        tid, exp = entry
        if exp <= time.monotonic():
            return None
        return tid

    def issue_memory_ticket(self, tenant_id: UUID | str, *, ttl_seconds: int = 60) -> str:
        """In-memory ticket issuer used solely by DB-free unit tests."""
        now = time.monotonic()
        expired = [t for t, (_, exp) in self._tickets.items() if exp <= now]
        for t in expired:
            del self._tickets[t]
        ticket = secrets.token_urlsafe(24)
        self._tickets[ticket] = (str(tenant_id), now + ttl_seconds)
        return ticket


async def run_pg_listen_loop(
    conninfo: str,
    broadcaster: EventBroadcaster,
    stop_event: asyncio.Event,
    *,
    channel: str = "bormosklad_events",
) -> None:
    """Maintain a single LISTEN connection with automatic reconnect."""
    import psycopg
    from psycopg import sql as pg_sql

    listen_stmt = pg_sql.SQL("LISTEN {}").format(pg_sql.Identifier(channel))
    while not stop_event.is_set():
        try:
            async with await psycopg.AsyncConnection.connect(conninfo, autocommit=True) as conn:
                await conn.execute(listen_stmt)
                async for notify in conn.notifies():
                    if stop_event.is_set():
                        break
                    broadcaster.publish(notify.payload)
        except asyncio.CancelledError:
            raise
        except Exception:
            if stop_event.is_set():
                break
            logger.exception("PG LISTEN loop disconnected; retrying in 2s")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=2.0)


event_broadcaster = EventBroadcaster()
