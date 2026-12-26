"""REST API v2 router for BormoStats Bridge (BormoBridge v1)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

import httpx
import orjson
from fastapi import APIRouter, Depends, Header, Query, Request, status
from psycopg.rows import dict_row

from bormosklad.api.auth import (
    AuthContext,
    is_token_revoked,
    issue_scoped_token,
    revoke_token,
    verify_scoped_token,
)
from bormosklad.api.v2.deps import DbPoolDep, has_scope, require_scope
from bormosklad.core.config import get_settings
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import AuthenticationError, PermissionDeniedError
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.iam.rbac import check_employee_abac
from bormosklad.modules.integrations.bormostats_bridge.schemas import (
    BridgeConnectRequest,
    BridgeConnectResponse,
    BridgeDiscoverResponse,
    BridgeErpDraftRequest,
    BridgeFboStockItem,
    BridgeFbsStockDelegateRequest,
    BridgeOpexExpenseItem,
    BridgePairingCodeResponse,
    BridgeRealizationReportPayload,
    BridgeSkuCogsItem,
    BridgeStatusRead,
    BridgeSyncOptions,
    BridgeSyncSummary,
)
from bormosklad.modules.integrations.bormostats_bridge.service import (
    count_bridge_links_and_fbo_warehouses,
    disconnect_bridge_connection,
    extract_bridge_credentials,
    generate_pairing_code,
    get_bridge_connection,
    peek_pairing_code_payload,
    resolve_bridge_peer_target,
    update_bridge_sync_options,
    upsert_bridge_connection,
    validate_bridge_peer_url,
    verify_and_consume_pairing_code,
    verify_and_consume_peer_pairing_code,
    verify_bridge_signature,
)
from bormosklad.services.bridge_sync import (
    auto_link_catalog_skus_in_tx,
    build_bridge_opex_payload_in_tx,
    build_bridge_peer_headers,
    compute_bridge_sku_cogs_in_tx,
    create_erp_draft_from_bridge_in_tx,
    fetch_peer_catalog_cards_with_pool,
    import_bridge_realization_in_tx,
    push_bridge_cogs_with_pool,
    push_bridge_opex_with_pool,
    sync_fbo_mirror_stocks_in_tx,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/integrations/bridge", tags=["bridge"])


async def _build_status_read(
    conn: Any,
    tenant_id: UUID,
) -> BridgeStatusRead:
    settings = get_settings()
    auto_peer = settings.bormostats_peer_url.strip() or None
    rec = await get_bridge_connection(conn, tenant_id)
    linked_cnt, fbo_wh_cnt = await count_bridge_links_and_fbo_warehouses(conn, tenant_id)
    if rec is None:
        return BridgeStatusRead(
            connected=False,
            status="DISCONNECTED",
            auto_discovered_peer_url=auto_peer,
            linked_skus_count=linked_cnt,
            fbo_mirror_warehouses_count=fbo_wh_cnt,
        )
    return BridgeStatusRead(
        connected=rec.status == "ACTIVE",
        status=rec.status,
        peer_base_url=rec.peer_base_url,
        peer_organization_id=rec.peer_organization_id,
        auto_discovered_peer_url=auto_peer,
        sync_options=BridgeSyncOptions.model_validate(rec.sync_options_json),
        linked_skus_count=linked_cnt,
        fbo_mirror_warehouses_count=fbo_wh_cnt,
        last_synced_at=rec.last_synced_at,
        last_error=rec.last_error,
    )


async def _authenticate_bridge_peer(
    request: Request,
    pool: DbPoolDep,
    authorization: Annotated[str | None, Header()] = None,
    x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    x_bridge_sig: Annotated[str | None, Header(alias="X-BormoBridge-Signature")] = None,
    x_bridge_ts: Annotated[str | None, Header(alias="X-BormoBridge-Timestamp")] = None,
    x_bridge_nonce: Annotated[str | None, Header(alias="X-Bridge-Nonce")] = None,
) -> AuthContext:
    """Authenticate either via scoped Bearer token (not revoked) or valid bridge HMAC."""
    if authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        ctx = verify_scoped_token(token)
        if await is_token_revoked(pool, ctx.tenant_id, ctx.token_id):
            raise AuthenticationError("Bridge token was revoked")
        return ctx

    if x_bridge_sig and x_bridge_ts and x_tenant_id:
        try:
            tenant_id = UUID(x_tenant_id)
            ts = int(x_bridge_ts)
        except ValueError as exc:
            raise AuthenticationError("Invalid bridge HMAC headers") from exc
        raw_body = await request.body()
        async with tenant_tx(pool, tenant_id) as conn:
            rec = await get_bridge_connection(conn, tenant_id)
            if rec is None or rec.status != "ACTIVE":
                raise AuthenticationError("Bridge connection is not active")
            creds = extract_bridge_credentials(rec)
            hmac_secret = str(creds.get("hmac_secret") or "")
            if not verify_bridge_signature(
                hmac_secret, ts, raw_body, x_bridge_sig, nonce=x_bridge_nonce
            ):
                raise AuthenticationError("Invalid bridge HMAC signature")
            if x_bridge_nonce or request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                nonce_part = x_bridge_nonce if x_bridge_nonce else x_bridge_sig
                replay_jti = (
                    "hmac:"
                    + hashlib.sha256(f"{tenant_id}:{ts}:{nonce_part}".encode()).hexdigest()[:40]
                )
                nonce_exp = datetime.now(UTC) + timedelta(seconds=310)
                await conn.execute("DELETE FROM vendor_jti_nonces WHERE expires_at <= NOW()")
                cur_nonce = await conn.execute(
                    """
                    INSERT INTO vendor_jti_nonces (jti, expires_at)
                    VALUES (%s, %s)
                    ON CONFLICT (jti) DO NOTHING
                    RETURNING jti
                    """,
                    (replay_jti, nonce_exp),
                )
                if await cur_nonce.fetchone() is None:
                    raise AuthenticationError("Bridge HMAC replay detected")
        return AuthContext(
            tenant_id=tenant_id,
            actor_id=None,
            can_view_cost=True,
            scopes=("integrations:read", "integrations:write"),
            token_id=f"hmac:{tenant_id}",
        )

    if x_tenant_id is not None and get_settings().allow_dev_tenant_header:
        try:
            tenant_uuid = UUID(x_tenant_id)
        except ValueError as exc:
            raise AuthenticationError("Invalid X-Tenant-Id header") from exc
        return AuthContext(
            tenant_id=tenant_uuid,
            actor_id=None,
            can_view_cost=True,
            scopes=("*",),
            token_id=f"header:{x_tenant_id}",
        )

    raise AuthenticationError("Missing bridge Bearer token or HMAC signature")


BridgePeerAuthDep = Annotated[AuthContext, Depends(_authenticate_bridge_peer)]


@router.get("/discover", response_model=BridgeDiscoverResponse)
async def discover_bridge() -> BridgeDiscoverResponse:
    """Public discovery endpoint for 1-Click Link."""
    settings = get_settings()
    return BridgeDiscoverResponse(
        product="bormosklad",
        version="1.1.0",
        bridge_protocol="v1",
        auto_link_ready=bool(settings.bormostats_peer_url.strip()),
    )


@router.post("/rotate-token", response_model=BridgeConnectResponse)
async def rotate_bridge_token(
    pool: DbPoolDep,
    auth: Annotated[AuthContext, Depends(require_scope("integrations:write"))],
) -> BridgeConnectResponse:
    """Rotate bridge_token and hmac_secret, revoking the old local_token_jti."""
    if not auth.can_view_cost:
        raise PermissionDeniedError("can_view_cost is required to rotate BormoBridge credentials")
    new_jti = str(uuid7())
    new_hmac_secret = secrets.token_hex(32)
    async with tenant_tx(pool, auth.tenant_id) as conn:
        rec = await get_bridge_connection(conn, auth.tenant_id)
        if rec is None or rec.status != "ACTIVE":
            raise AuthenticationError("Bridge connection is not active")
        old_jti = rec.local_token_jti
        old_creds = extract_bridge_credentials(rec)
        new_creds = dict(old_creds)
        new_creds["hmac_secret"] = new_hmac_secret
        new_token = issue_scoped_token(
            tenant_id=auth.tenant_id,
            can_view_cost=True,
            scopes=(
                "integrations:read",
                "integrations:write",
                "docs:read",
                "docs:write",
                "inventory:read",
                "finance:read",
                "mrp:write",
            ),
            ttl_seconds=365 * 86_400,
            token_id=new_jti,
        )
        await upsert_bridge_connection(
            conn,
            auth.tenant_id,
            peer_base_url=rec.peer_base_url,
            peer_organization_id=rec.peer_organization_id,
            local_token_jti=new_jti,
            credentials=new_creds,
            sync_options=BridgeSyncOptions.model_validate(rec.sync_options_json),
        )
        status_read = await _build_status_read(conn, auth.tenant_id)
    if old_jti:
        await revoke_token(
            pool,
            auth.tenant_id,
            old_jti,
            datetime.now(UTC) + timedelta(days=366),
        )
    return BridgeConnectResponse(
        **status_read.model_dump(),
        tenant_id=auth.tenant_id,
        bridge_token=new_token,
        hmac_secret=new_hmac_secret,
        local_token_jti=new_jti,
    )


@router.get("/status", response_model=BridgeStatusRead)
async def get_bridge_status(
    pool: DbPoolDep,
    auth: Annotated[AuthContext, Depends(require_scope("integrations:read"))],
) -> BridgeStatusRead:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        return await _build_status_read(conn, auth.tenant_id)


@router.post("/pairing-code", response_model=BridgePairingCodeResponse)
async def create_bridge_pairing_code(
    auth: Annotated[AuthContext, Depends(require_scope("integrations:write"))],
) -> BridgePairingCodeResponse:
    return generate_pairing_code(auth.tenant_id)


@router.post("/connect", response_model=BridgeConnectResponse)
async def connect_bridge(
    pool: DbPoolDep,
    payload: BridgeConnectRequest,
    authorization: Annotated[str | None, Header()] = None,
    x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
    x_bridge_shared_secret: Annotated[
        str | None, Header(alias="X-BormoBridge-Shared-Secret")
    ] = None,
) -> BridgeConnectResponse:
    """1-Click Link handshake: authenticate via Bearer, pairing_code, or shared secret."""
    settings = get_settings()
    tenant_id: UUID | None = None

    if authorization and authorization.startswith("Bearer "):
        ctx = verify_scoped_token(authorization.removeprefix("Bearer ").strip())
        if await is_token_revoked(pool, ctx.tenant_id, ctx.token_id):
            raise AuthenticationError("Token was revoked")
        if not has_scope(ctx, "integrations:write"):
            raise PermissionDeniedError("Missing required scope: integrations:write")
        if not ctx.can_view_cost:
            raise PermissionDeniedError("can_view_cost is required to connect BormoBridge")
        tenant_id = ctx.tenant_id
    elif (x_tenant_id is not None and settings.allow_dev_tenant_header) or (
        x_bridge_shared_secret
        and settings.bridge_shared_secret
        and hmac.compare_digest(x_bridge_shared_secret, settings.bridge_shared_secret)
        and x_tenant_id
    ):
        try:
            tenant_id = UUID(x_tenant_id)
        except ValueError as exc:
            raise AuthenticationError("Invalid X-Tenant-Id header") from exc

    pairing_payload: dict[str, Any] | None = None
    if payload.pairing_code:
        pairing_payload = peek_pairing_code_payload(payload.pairing_code)
        if "tid" in pairing_payload:
            if tenant_id is None:
                try:
                    tenant_id = UUID(str(pairing_payload["tid"]))
                except (ValueError, TypeError) as exc:
                    raise PermissionDeniedError("Malformed bridge pairing code") from exc
        elif "org_id" in pairing_payload:
            if tenant_id is None:
                raise AuthenticationError(
                    "Bearer token or X-Tenant-Id required with peer pairing code"
                )
        else:
            raise PermissionDeniedError("Malformed bridge pairing code")
    elif tenant_id is None:
        raise AuthenticationError("Missing Bearer token or valid pairing_code")

    pairing_url = str(pairing_payload.get("url") or "").strip() if pairing_payload else ""
    pairing_org = str(pairing_payload.get("org_id") or "").strip() if pairing_payload else ""
    effective_org_id = (
        pairing_org
        if pairing_org and payload.peer_organization_id == "default"
        else payload.peer_organization_id
    )
    raw_peer_url = payload.peer_base_url or settings.bormostats_peer_url.strip() or pairing_url
    if not raw_peer_url:
        raise AuthenticationError("peer_base_url is required when BORMOSTATS_PEER_URL is unset")
    peer_url = await validate_bridge_peer_url(raw_peer_url)

    local_jti = str(uuid7())
    hmac_secret = payload.hmac_secret or secrets.token_hex(32)

    async with tenant_tx(pool, tenant_id) as conn:
        if payload.pairing_code and pairing_payload is not None:
            if "tid" in pairing_payload:
                await verify_and_consume_pairing_code(
                    conn,
                    payload.pairing_code,
                    expected_tenant_id=tenant_id,
                )
            else:
                await verify_and_consume_peer_pairing_code(conn, payload.pairing_code)

        bridge_token = issue_scoped_token(
            tenant_id=tenant_id,
            can_view_cost=True,
            scopes=(
                "integrations:read",
                "integrations:write",
                "docs:read",
                "docs:write",
                "inventory:read",
                "finance:read",
                "mrp:write",
            ),
            ttl_seconds=365 * 86_400,
            token_id=local_jti,
        )
        await upsert_bridge_connection(
            conn,
            tenant_id,
            peer_base_url=peer_url,
            peer_organization_id=effective_org_id,
            local_token_jti=local_jti,
            credentials={
                "peer_api_key": payload.peer_api_key or "",
                "hmac_secret": hmac_secret,
            },
            sync_options=payload.sync_options,
        )
        await auto_link_catalog_skus_in_tx(conn, tenant_id)
        await enqueue_task(
            conn,
            queue_name="integrations",
            task_name="integrations.bridge_initial_reconcile",
            args={"tenant_id": str(tenant_id)},
            queueing_lock=f"bridge_reconcile:{tenant_id}",
        )
        status_read = await _build_status_read(conn, tenant_id)

    return BridgeConnectResponse(
        **status_read.model_dump(),
        tenant_id=tenant_id,
        bridge_token=bridge_token,
        hmac_secret=hmac_secret,
        local_token_jti=local_jti,
    )


@router.put("/options", response_model=BridgeStatusRead)
async def update_bridge_options(
    pool: DbPoolDep,
    auth: BridgePeerAuthDep,
    payload: BridgeSyncOptions,
    x_bridge_origin: Annotated[str | None, Header(alias="X-BormoBridge-Origin")] = None,
) -> BridgeStatusRead:
    if not has_scope(auth, "integrations:write"):
        raise PermissionDeniedError("Missing required scope: integrations:write")
    peer_notify: tuple[str, str, str, str] | None = None
    async with tenant_tx(pool, auth.tenant_id) as conn:
        rec = await update_bridge_sync_options(conn, auth.tenant_id, payload)
        status_read = await _build_status_read(conn, auth.tenant_id)
        if rec is not None and rec.status == "ACTIVE" and x_bridge_origin != "bormostats":
            creds = extract_bridge_credentials(rec)
            peer_notify = (
                rec.peer_base_url,
                rec.peer_organization_id,
                str(creds.get("hmac_secret") or ""),
                str(creds.get("peer_api_key") or ""),
            )
    if peer_notify is not None:
        peer_url, org_id, hmac_secret, peer_api_key = peer_notify
        try:
            validated_url, orig_host, host_hdr = await resolve_bridge_peer_target(peer_url)
            body = orjson.dumps(payload.model_dump())
            headers = build_bridge_peer_headers(
                hmac_secret, peer_api_key, body, organization_id=org_id
            )
            headers["X-BormoBridge-Origin"] = "bormosklad"
            headers["Host"] = host_hdr
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
                await client.put(
                    f"{validated_url}/api/v1/bridge/options",
                    content=body,
                    headers=headers,
                    extensions={"sni_hostname": orig_host},
                )
        except Exception as exc:
            logger.warning("Bridge peer options sync failed: %s", exc)
    return status_read


@router.post("/sync-now", response_model=BridgeSyncSummary)
async def sync_bridge_now(
    pool: DbPoolDep,
    auth: Annotated[AuthContext, Depends(require_scope("integrations:write"))],
) -> BridgeSyncSummary:
    peer_cards = await fetch_peer_catalog_cards_with_pool(pool, auth.tenant_id)
    async with tenant_tx(pool, auth.tenant_id) as conn:
        linked = await auto_link_catalog_skus_in_tx(
            conn, auth.tenant_id, peer_cards=peer_cards or None
        )
    cogs_cnt, cogs_pushed = await push_bridge_cogs_with_pool(pool, auth.tenant_id)
    opex_cnt, opex_pushed = await push_bridge_opex_with_pool(pool, auth.tenant_id)
    async with tenant_tx(pool, auth.tenant_id) as conn:
        rec = await get_bridge_connection(conn, auth.tenant_id)
    return BridgeSyncSummary(
        status="ok" if rec and rec.status == "ACTIVE" else "disconnected",
        linked_skus=linked,
        cogs_items=cogs_cnt,
        opex_items=opex_cnt,
        pushed_to_peer=cogs_pushed or opex_pushed,
        error=rec.last_error if rec else None,
    )


@router.post("/ping")
async def ping_bridge_peer(
    pool: DbPoolDep,
    auth: Annotated[AuthContext, Depends(require_scope("integrations:read"))],
) -> dict[str, Any]:
    """Check live connectivity to BormoStats peer and measure roundtrip latency."""
    settings = get_settings()
    async with tenant_tx(pool, auth.tenant_id) as conn:
        rec = await get_bridge_connection(conn, auth.tenant_id)
        peer_url = rec.peer_base_url if rec else settings.bormostats_peer_url.strip()
        creds = extract_bridge_credentials(rec) if rec else {}
        org_id = rec.peer_organization_id if rec else ""
    if not peer_url:
        return {"ok": False, "error": "BormoStats peer URL is not configured"}
    t0 = time.perf_counter()
    try:
        validated, orig_host, host_hdr = await resolve_bridge_peer_target(peer_url)
        headers = build_bridge_peer_headers(
            str(creds.get("hmac_secret") or ""),
            str(creds.get("peer_api_key") or ""),
            b"",
            organization_id=org_id or None,
        )
        headers["Host"] = host_hdr
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
            resp = await client.get(
                f"{validated}/api/v1/bridge/discover",
                headers=headers,
                extensions={"sni_hostname": orig_host},
            )
            resp.raise_for_status()
            data = resp.json()
        return {"ok": True, "latency_ms": round((time.perf_counter() - t0) * 1000, 1), "peer": data}
    except Exception as exc:
        return {
            "ok": False,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "error": str(exc)[:300],
        }


@router.post("/disconnect", response_model=BridgeStatusRead)
async def disconnect_bridge(
    pool: DbPoolDep,
    auth: BridgePeerAuthDep,
    x_bridge_origin: Annotated[str | None, Header(alias="X-BormoBridge-Origin")] = None,
) -> BridgeStatusRead:
    """1-Click Unlink: revoke service token, notify peer, and preserve all data."""
    if not has_scope(auth, "integrations:write"):
        raise PermissionDeniedError("Missing required scope: integrations:write")
    peer_notify: tuple[str, str, str, str] | None = None
    async with tenant_tx(pool, auth.tenant_id) as conn:
        existing = await get_bridge_connection(conn, auth.tenant_id)
        if existing is not None and existing.status == "ACTIVE" and x_bridge_origin != "bormostats":
            creds = extract_bridge_credentials(existing)
            peer_notify = (
                existing.peer_base_url,
                existing.peer_organization_id,
                str(creds.get("hmac_secret") or ""),
                str(creds.get("peer_api_key") or ""),
            )
        await disconnect_bridge_connection(conn, auth.tenant_id)
        status_read = await _build_status_read(conn, auth.tenant_id)

    if peer_notify is not None:
        peer_url, org_id, hmac_secret, peer_api_key = peer_notify
        try:
            validated_url, orig_host, host_hdr = await resolve_bridge_peer_target(peer_url)
            body = orjson.dumps({"tenant_id": str(auth.tenant_id)})
            headers = build_bridge_peer_headers(
                hmac_secret, peer_api_key, body, organization_id=org_id
            )
            headers["X-BormoBridge-Origin"] = "bormosklad"
            headers["Host"] = host_hdr
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
                await client.post(
                    f"{validated_url}/api/v1/bridge/disconnect",
                    content=body,
                    headers=headers,
                    extensions={"sni_hostname": orig_host},
                )
        except Exception as exc:
            logger.warning("Bridge peer disconnect notify failed: %s", exc)
    return status_read


@router.get("/cogs", response_model=list[BridgeSkuCogsItem])
async def get_bridge_cogs(
    pool: DbPoolDep,
    auth: BridgePeerAuthDep,
    effective_day: Annotated[date | None, Query()] = None,
) -> list[BridgeSkuCogsItem]:
    if not auth.can_view_cost:
        raise PermissionDeniedError("Cost view permission required")
    allowed_wh: frozenset[UUID] | None = None
    async with tenant_tx(pool, auth.tenant_id) as conn:
        if auth.actor_id is not None:
            emp = await check_employee_abac(
                conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
            )
            if emp.allowed_warehouse_ids:
                allowed_wh = frozenset(emp.allowed_warehouse_ids)
        return await compute_bridge_sku_cogs_in_tx(
            conn,
            auth.tenant_id,
            allowed_warehouse_ids=allowed_wh,
            effective_day=effective_day,
        )


@router.get("/opex", response_model=list[BridgeOpexExpenseItem])
async def get_bridge_opex(
    pool: DbPoolDep,
    auth: BridgePeerAuthDep,
    date_from: Annotated[date | None, Query()] = None,
    date_to: Annotated[date | None, Query()] = None,
    updated_since: Annotated[datetime | None, Query()] = None,
    include_deleted: Annotated[bool, Query()] = False,
) -> list[BridgeOpexExpenseItem]:
    if not has_scope(auth, "integrations:read"):
        raise PermissionDeniedError("Missing required scope: integrations:read")
    async with tenant_tx(pool, auth.tenant_id) as conn:
        return await build_bridge_opex_payload_in_tx(
            conn,
            auth.tenant_id,
            date_from=date_from,
            date_to=date_to,
            updated_since=updated_since,
            include_deleted=include_deleted,
        )


@router.post("/fbo-stocks", status_code=status.HTTP_200_OK)
async def post_bridge_fbo_stocks(
    pool: DbPoolDep,
    auth: BridgePeerAuthDep,
    items: list[BridgeFboStockItem],
) -> dict[str, Any]:
    if not has_scope(auth, "integrations:write"):
        raise PermissionDeniedError("Missing required scope: integrations:write")
    async with tenant_tx(pool, auth.tenant_id) as conn:
        return await sync_fbo_mirror_stocks_in_tx(conn, auth.tenant_id, items)


@router.post("/realization-report", status_code=status.HTTP_200_OK)
async def post_bridge_realization_report(
    pool: DbPoolDep,
    auth: BridgePeerAuthDep,
    payload: BridgeRealizationReportPayload,
) -> dict[str, Any]:
    if not has_scope(auth, "integrations:write"):
        raise PermissionDeniedError("Missing required scope: integrations:write")
    async with tenant_tx(pool, auth.tenant_id) as conn:
        return await import_bridge_realization_in_tx(conn, auth.tenant_id, payload)


@router.post("/erp-drafts", status_code=status.HTTP_201_CREATED)
async def post_bridge_erp_draft(
    pool: DbPoolDep,
    auth: BridgePeerAuthDep,
    payload: BridgeErpDraftRequest,
) -> dict[str, Any]:
    if not has_scope(auth, "integrations:write"):
        raise PermissionDeniedError("Missing required scope: integrations:write")
    async with tenant_tx(pool, auth.tenant_id) as conn:
        return await create_erp_draft_from_bridge_in_tx(conn, auth.tenant_id, payload)


async def _delegate_fbs_items(
    pool: DbPoolDep,
    tenant_id: UUID,
    items: list[BridgeFbsStockDelegateRequest],
) -> dict[str, Any]:
    provider_map = {"wb": "wildberries", "ozon": "ozon", "ym": "yandex_market"}
    channel_ids: set[UUID] = set()
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        for payload in items:
            provider = provider_map[payload.marketplace]
            await cur.execute(
                """
                UPDATE stock_sync_state AS s
                SET target_qty = %s,
                    version = s.version + 1,
                    updated_at = NOW()
                FROM marketplace_channels AS mc, warehouses AS w
                WHERE s.tenant_id = %s
                  AND s.external_sku = %s
                  AND mc.tenant_id = s.tenant_id
                  AND mc.id = s.channel_id
                  AND mc.provider = %s
                  AND mc.enabled = TRUE
                  AND w.tenant_id = s.tenant_id
                  AND w.id = s.warehouse_id
                  AND w.is_fbo_mirror IS FALSE
                  AND (%s::uuid IS NULL OR s.warehouse_id = %s)
                RETURNING s.channel_id
                """,
                (
                    payload.target_qty,
                    tenant_id,
                    payload.offer_id,
                    provider,
                    payload.warehouse_id,
                    payload.warehouse_id,
                ),
            )
            for r in await cur.fetchall():
                channel_ids.add(UUID(str(r["channel_id"])))
        sorted_channels = sorted(channel_ids, key=str)
        for ch_id in sorted_channels:
            await enqueue_task(
                conn,
                queue_name="marketplaces",
                task_name="integrations.sync_marketplace_channel",
                args={"tenant_id": str(tenant_id), "channel_id": str(ch_id)},
                queueing_lock=f"q:mp_sync:{tenant_id}:{ch_id}",
            )
    status_str = "queued" if channel_ids else "no_matching_channel"
    return {"status": status_str, "channels": len(channel_ids), "items": len(items)}


@router.post("/fbs-stock-delegate", status_code=status.HTTP_200_OK)
async def post_bridge_fbs_stock_delegate(
    pool: DbPoolDep,
    auth: BridgePeerAuthDep,
    payload: BridgeFbsStockDelegateRequest,
) -> dict[str, Any]:
    """Delegate FBS stock update from BormoStats through versioned `stock_sync_state`."""
    if not has_scope(auth, "integrations:write"):
        raise PermissionDeniedError("Missing required scope: integrations:write")
    res = await _delegate_fbs_items(pool, auth.tenant_id, [payload])
    return {"status": res["status"], "channels": res["channels"]}


@router.post("/fbs-stock-delegate-batch", status_code=status.HTTP_200_OK)
async def post_bridge_fbs_stock_delegate_batch(
    pool: DbPoolDep,
    auth: BridgePeerAuthDep,
    items: list[BridgeFbsStockDelegateRequest],
) -> dict[str, Any]:
    """Batch-delegate FBS stock updates from BormoStats in a single HTTP roundtrip."""
    if not has_scope(auth, "integrations:write"):
        raise PermissionDeniedError("Missing required scope: integrations:write")
    return await _delegate_fbs_items(pool, auth.tenant_id, items)
