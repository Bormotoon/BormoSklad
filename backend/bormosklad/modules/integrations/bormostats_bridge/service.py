"""Service layer for BormoStats Bridge (BormoBridge v1): pairing, HMAC, SSRF, CRUD."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlparse
from uuid import UUID

import sqlalchemy as sa
from psycopg.types.json import Jsonb

from bormosklad.core.config import get_settings
from bormosklad.core.crypto import decrypt_credentials, encrypt_credentials
from bormosklad.core.db import fetch_all_sa, fetch_one_sa
from bormosklad.core.errors import PermissionDeniedError
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.integrations.bormostats_bridge.schemas import (
    BridgeConnectionRecord,
    BridgePairingCodeResponse,
    BridgeSkuLinkRecord,
    BridgeSkuLinkUpsert,
    BridgeSyncOptions,
)
from bormosklad.modules.integrations.bormostats_bridge.tables import (
    bridge_connections_table,
    bridge_sku_links_table,
)
from bormosklad.modules.integrations.webhooks import resolve_webhook_target

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg import AsyncConnection

_PAIRING_PREFIX = "bbp_"
_CLOUD_METADATA_HOSTS = frozenset({"169.254.169.254", "metadata.google.internal"})


def _resolve_pairing_secret(secret: str | None = None) -> str:
    if secret:
        return secret
    settings = get_settings()
    return settings.bridge_shared_secret or settings.secret_key


def generate_pairing_code(
    tenant_id: UUID,
    ttl_seconds: int = 600,
    *,
    secret: str | None = None,
    base_url: str | None = None,
) -> BridgePairingCodeResponse:
    """Generate a single-use HMAC-signed pairing code `bbp_<payload>.<sig>`."""
    now = datetime.now(UTC)
    expires_at = now + timedelta(seconds=ttl_seconds)
    settings = get_settings()
    resolved_url = (
        base_url
        if base_url is not None
        else (settings.bridge_self_url.strip() or settings.base_url)
    )
    payload = {
        "tid": str(tenant_id),
        "jti": uuid7().hex,
        "exp": int(expires_at.timestamp()),
        "url": resolved_url.strip().rstrip("/"),
    }
    raw_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64_payload = base64.urlsafe_b64encode(raw_json).decode("ascii").rstrip("=")
    signing_key = _resolve_pairing_secret(secret).encode("utf-8")
    sig = hmac.new(signing_key, b64_payload.encode("ascii"), hashlib.sha256).hexdigest()
    return BridgePairingCodeResponse(
        pairing_code=f"{_PAIRING_PREFIX}{b64_payload}.{sig}",
        expires_at=expires_at,
    )


def peek_pairing_code_payload(pairing_code: str) -> dict[str, Any]:
    """Decode the JSON payload of a `bbp_...` pairing code without consuming its JTI."""
    cleaned = pairing_code.strip()
    if not cleaned.startswith(_PAIRING_PREFIX) or "." not in cleaned:
        raise PermissionDeniedError("Invalid bridge pairing code format")
    b64_payload = cleaned.removeprefix(_PAIRING_PREFIX).split(".", 1)[0]
    pad_len = (-len(b64_payload)) % 4
    try:
        raw = base64.urlsafe_b64decode((b64_payload + ("=" * pad_len)).encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Payload must be a JSON object")
    except (ValueError, TypeError) as exc:
        raise PermissionDeniedError("Malformed bridge pairing code payload") from exc
    return cast("dict[str, Any]", data)


async def verify_and_consume_peer_pairing_code(
    conn: AsyncConnection,
    pairing_code: str,
    *,
    secret: str | None = None,
) -> dict[str, Any]:
    """Verify HMAC (shared secret), TTL, and single-use JTI for a peer pairing code."""
    cleaned = pairing_code.strip()
    if not cleaned.startswith(_PAIRING_PREFIX) or "." not in cleaned:
        raise PermissionDeniedError("Invalid bridge pairing code format")
    body = cleaned.removeprefix(_PAIRING_PREFIX)
    b64_payload, sig = body.split(".", 1)

    shared = (secret if secret is not None else get_settings().bridge_shared_secret).strip()
    if not shared:
        raise PermissionDeniedError(
            "BORMO_BRIDGE_SHARED_SECRET is required to verify peer-issued pairing codes"
        )
    expected_sig = hmac.new(
        shared.encode("utf-8"), b64_payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        raise PermissionDeniedError("Invalid peer bridge pairing code signature")

    pairing_payload = peek_pairing_code_payload(cleaned)
    await consume_peer_pairing_code_nonce(conn, pairing_payload)
    return pairing_payload


async def consume_peer_pairing_code_nonce(
    conn: AsyncConnection,
    pairing_payload: dict[str, Any],
) -> None:
    """Validate TTL and single-use JTI replay protection for a peer-issued pairing code."""
    try:
        jti = str(pairing_payload["jti"])
        exp_ts = int(pairing_payload["exp"])
    except (KeyError, ValueError, TypeError) as exc:
        raise PermissionDeniedError("Malformed peer pairing code payload") from exc

    now_dt = datetime.now(UTC)
    if exp_ts < int(now_dt.timestamp()):
        raise PermissionDeniedError("Bridge pairing code expired")

    nonce_exp = max(now_dt + timedelta(minutes=10), datetime.fromtimestamp(exp_ts, tz=UTC))
    await conn.execute("DELETE FROM vendor_jti_nonces WHERE expires_at <= NOW()")
    cur = await conn.execute(
        """
        INSERT INTO vendor_jti_nonces (jti, expires_at)
        VALUES (%s, %s)
        ON CONFLICT (jti) DO NOTHING
        RETURNING jti
        """,
        (jti, nonce_exp),
    )
    if await cur.fetchone() is None:
        raise PermissionDeniedError("Bridge pairing code replay detected")


async def verify_and_consume_pairing_code(
    conn: AsyncConnection,
    pairing_code: str,
    *,
    expected_tenant_id: UUID | None = None,
    secret: str | None = None,
) -> tuple[UUID, str]:
    """Verify HMAC signature, TTL, and single-use JTI replay protection via `vendor_jti_nonces`."""
    cleaned = pairing_code.strip()
    if not cleaned.startswith(_PAIRING_PREFIX) or "." not in cleaned:
        raise PermissionDeniedError("Invalid bridge pairing code format")
    body = cleaned.removeprefix(_PAIRING_PREFIX)
    b64_payload, sig = body.split(".", 1)

    signing_key = _resolve_pairing_secret(secret).encode("utf-8")
    expected_sig = hmac.new(signing_key, b64_payload.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        raise PermissionDeniedError("Invalid bridge pairing code signature")

    pad_len = (-len(b64_payload)) % 4
    try:
        raw = base64.urlsafe_b64decode((b64_payload + ("=" * pad_len)).encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
        tid = UUID(str(data["tid"]))
        jti = str(data["jti"])
        exp_ts = int(data["exp"])
    except (ValueError, KeyError, TypeError) as exc:
        raise PermissionDeniedError("Malformed bridge pairing code payload") from exc

    if expected_tenant_id is not None and tid != expected_tenant_id:
        raise PermissionDeniedError("Pairing code belongs to another tenant")

    now_dt = datetime.now(UTC)
    if exp_ts < int(now_dt.timestamp()):
        raise PermissionDeniedError("Bridge pairing code expired")

    nonce_exp = max(now_dt + timedelta(minutes=10), datetime.fromtimestamp(exp_ts, tz=UTC))
    await conn.execute("DELETE FROM vendor_jti_nonces WHERE expires_at <= NOW()")
    cur = await conn.execute(
        """
        INSERT INTO vendor_jti_nonces (jti, expires_at)
        VALUES (%s, %s)
        ON CONFLICT (jti) DO NOTHING
        RETURNING jti
        """,
        (jti, nonce_exp),
    )
    if await cur.fetchone() is None:
        raise PermissionDeniedError("Bridge pairing code replay detected")

    return tid, jti


def compute_bridge_signature(hmac_secret: str, timestamp: int, body: bytes) -> str:
    """Compute `v1=<hex>` HMAC-SHA256 signature over `<timestamp>.<body>`."""
    msg = f"{timestamp}.".encode() + body
    digest = hmac.new(hmac_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"v1={digest}"


def verify_bridge_signature(
    hmac_secret: str,
    timestamp: int,
    body: bytes,
    signature: str,
    *,
    max_skew_seconds: int = 300,
    now_ts: int | None = None,
) -> bool:
    """Verify `v1=<hex>` signature with constant-time compare and 300s replay window."""
    if not hmac_secret or not signature.startswith("v1="):
        return False
    current_ts = int(datetime.now(UTC).timestamp()) if now_ts is None else now_ts
    if abs(current_ts - timestamp) > max_skew_seconds:
        return False
    expected = compute_bridge_signature(hmac_secret, timestamp, body)
    return hmac.compare_digest(expected, signature)


async def validate_bridge_peer_url(
    url: str,
    *,
    allow_private: bool | None = None,
    resolve_dns: bool | None = None,
) -> str:
    """Validate peer base URL, unconditionally blocking cloud metadata and control chars."""
    cleaned = url.strip().rstrip("/")
    if not cleaned or any(ord(ch) < 32 for ch in cleaned):
        raise ValueError("Invalid peer_base_url")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("peer_base_url must use http or https scheme with a valid host")
    host = parsed.hostname.lower()
    if host in _CLOUD_METADATA_HOSTS:
        raise ValueError("peer_base_url cannot target cloud metadata endpoints")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        v4 = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip
        if str(v4) in _CLOUD_METADATA_HOSTS:
            raise ValueError("peer_base_url cannot target cloud metadata endpoints")
        if v4.is_link_local or v4.is_multicast or v4.is_unspecified:
            raise ValueError("peer_base_url cannot target link-local or reserved IP")

    use_private = (
        get_settings().bridge_allow_private_targets if allow_private is None else allow_private
    )
    if not use_private:
        should_resolve = True if resolve_dns is None else resolve_dns
        if should_resolve:
            await resolve_webhook_target(cleaned)
        else:
            from bormosklad.modules.integrations.webhooks import validate_webhook_target_ip

            await validate_webhook_target_ip(cleaned, resolve_dns=False)
    return cleaned


def extract_bridge_credentials(record: BridgeConnectionRecord) -> dict[str, Any]:
    """Decrypt stored credentials_json for a bridge connection."""
    return decrypt_credentials(record.credentials_json)


async def get_bridge_connection(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    peer_product: str = "bormostats",
) -> BridgeConnectionRecord | None:
    stmt = sa.select(bridge_connections_table).where(
        bridge_connections_table.c.tenant_id == tenant_id,
        bridge_connections_table.c.peer_product == peer_product,
    )
    row = await fetch_one_sa(conn, stmt)
    return BridgeConnectionRecord.model_validate(row) if row is not None else None


async def upsert_bridge_connection(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    peer_base_url: str,
    peer_organization_id: str,
    local_token_jti: str,
    credentials: dict[str, Any],
    sync_options: BridgeSyncOptions,
    peer_product: str = "bormostats",
) -> BridgeConnectionRecord:
    now = datetime.now(UTC)
    enc_creds = encrypt_credentials(credentials) if credentials else {}
    existing = await get_bridge_connection(conn, tenant_id, peer_product=peer_product)
    if existing is None:
        stmt = (
            sa.insert(bridge_connections_table)
            .values(
                id=uuid7(),
                tenant_id=tenant_id,
                peer_product=peer_product,
                peer_base_url=peer_base_url,
                peer_organization_id=peer_organization_id,
                status="ACTIVE",
                local_token_jti=local_token_jti,
                credentials_json=Jsonb(enc_creds),
                sync_options_json=Jsonb(sync_options.model_dump()),
                last_error=None,
                connected_at=now,
                disconnected_at=None,
                updated_at=now,
            )
            .returning(*bridge_connections_table.c)
        )
    else:
        stmt = (
            sa.update(bridge_connections_table)
            .where(
                bridge_connections_table.c.tenant_id == tenant_id,
                bridge_connections_table.c.peer_product == peer_product,
            )
            .values(
                peer_base_url=peer_base_url,
                peer_organization_id=peer_organization_id,
                status="ACTIVE",
                local_token_jti=local_token_jti,
                credentials_json=Jsonb(enc_creds),
                sync_options_json=Jsonb(sync_options.model_dump()),
                last_error=None,
                connected_at=now,
                disconnected_at=None,
                updated_at=now,
            )
            .returning(*bridge_connections_table.c)
        )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return BridgeConnectionRecord.model_validate(row)


async def update_bridge_sync_options(
    conn: AsyncConnection,
    tenant_id: UUID,
    sync_options: BridgeSyncOptions,
    *,
    peer_product: str = "bormostats",
) -> BridgeConnectionRecord | None:
    now = datetime.now(UTC)
    stmt = (
        sa.update(bridge_connections_table)
        .where(
            bridge_connections_table.c.tenant_id == tenant_id,
            bridge_connections_table.c.peer_product == peer_product,
        )
        .values(
            sync_options_json=Jsonb(sync_options.model_dump()),
            updated_at=now,
        )
        .returning(*bridge_connections_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    return BridgeConnectionRecord.model_validate(row) if row is not None else None


async def mark_bridge_sync_result(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    last_error: str | None = None,
    peer_product: str = "bormostats",
) -> None:
    now = datetime.now(UTC)
    values: dict[str, Any] = {"last_error": last_error, "updated_at": now}
    if last_error is None:
        values["last_synced_at"] = now
    stmt = (
        sa.update(bridge_connections_table)
        .where(
            bridge_connections_table.c.tenant_id == tenant_id,
            bridge_connections_table.c.peer_product == peer_product,
        )
        .values(**values)
        .returning(bridge_connections_table.c.id)
    )
    await fetch_one_sa(conn, stmt)


async def disconnect_bridge_connection(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    peer_product: str = "bormostats",
) -> BridgeConnectionRecord | None:
    """Disconnect bridge, revoke `local_token_jti` in `revoked_tokens`, preserve all data."""
    current = await get_bridge_connection(conn, tenant_id, peer_product=peer_product)
    if current is None:
        return None
    now = datetime.now(UTC)
    if current.local_token_jti:
        await conn.execute(
            """
            INSERT INTO revoked_tokens (jti, tenant_id, expires_at)
            VALUES (%s, %s, %s)
            ON CONFLICT (jti) DO NOTHING
            """,
            (current.local_token_jti, tenant_id, now + timedelta(days=365)),
        )
    stmt = (
        sa.update(bridge_connections_table)
        .where(
            bridge_connections_table.c.tenant_id == tenant_id,
            bridge_connections_table.c.peer_product == peer_product,
        )
        .values(
            status="DISCONNECTED",
            credentials_json=Jsonb({}),
            disconnected_at=now,
            updated_at=now,
        )
        .returning(*bridge_connections_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    return BridgeConnectionRecord.model_validate(row) if row is not None else None


async def list_bridge_sku_links(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    marketplace: str | None = None,
) -> list[BridgeSkuLinkRecord]:
    stmt = sa.select(bridge_sku_links_table).where(bridge_sku_links_table.c.tenant_id == tenant_id)
    if marketplace is not None:
        stmt = stmt.where(bridge_sku_links_table.c.marketplace == marketplace)
    stmt = stmt.order_by(bridge_sku_links_table.c.offer_id)
    rows = await fetch_all_sa(conn, stmt)
    return [BridgeSkuLinkRecord.model_validate(r) for r in rows]


async def upsert_bridge_sku_links(
    conn: AsyncConnection,
    tenant_id: UUID,
    links: Sequence[BridgeSkuLinkUpsert],
) -> int:
    if not links:
        return 0
    now = datetime.now(UTC)
    ids = [uuid7() for _ in links]
    assortment_ids = [link.assortment_id for link in links]
    offer_ids = [link.offer_id for link in links]
    marketplaces = [link.marketplace for link in links]
    external_ids = [link.external_product_id for link in links]
    auto_flags = [link.auto_linked for link in links]
    await conn.execute(
        """
        INSERT INTO bridge_sku_links (
            id, tenant_id, assortment_id, offer_id, marketplace,
            external_product_id, auto_linked, updated_at
        )
        SELECT
            u.id, %s, u.assortment_id, u.offer_id, u.marketplace,
            u.external_product_id, u.auto_linked, %s
        FROM unnest(
            %s::uuid[],
            %s::uuid[],
            %s::text[],
            %s::text[],
            %s::text[],
            %s::boolean[]
        ) AS u(id, assortment_id, offer_id, marketplace, external_product_id, auto_linked)
        ON CONFLICT (tenant_id, marketplace, offer_id)
        DO UPDATE SET
            assortment_id = EXCLUDED.assortment_id,
            external_product_id = COALESCE(
                EXCLUDED.external_product_id,
                bridge_sku_links.external_product_id
            ),
            auto_linked = EXCLUDED.auto_linked,
            updated_at = EXCLUDED.updated_at
        """,
        (
            tenant_id,
            now,
            ids,
            assortment_ids,
            offer_ids,
            marketplaces,
            external_ids,
            auto_flags,
        ),
    )
    return len(links)


async def count_bridge_links_and_fbo_warehouses(
    conn: AsyncConnection,
    tenant_id: UUID,
) -> tuple[int, int]:
    """Return `(linked_skus_count, fbo_mirror_warehouses_count)`."""
    cur_links = await conn.execute(
        "SELECT COUNT(*) AS cnt FROM bridge_sku_links WHERE tenant_id = %s",
        (tenant_id,),
    )
    links_row = await cur_links.fetchone()
    links_cnt = int(links_row[0]) if links_row else 0

    cur_wh = await conn.execute(
        """
        SELECT COUNT(*) AS cnt
        FROM warehouses
        WHERE tenant_id = %s AND is_fbo_mirror IS TRUE AND archived IS FALSE
        """,
        (tenant_id,),
    )
    wh_row = await cur_wh.fetchone()
    wh_cnt = int(wh_row[0]) if wh_row else 0
    return links_cnt, wh_cnt
