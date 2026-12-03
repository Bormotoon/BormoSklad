"""Vendor API 1.0: JWT + JTI replay protection, app lifecycle, and context keys."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, status
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.config import get_settings
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import PermissionDeniedError
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


class VendorAppInstallRequest(BaseModel):
    app_uid: str
    name: str
    tenant_id: UUID
    widgets: list[dict[str, Any]] = Field(default_factory=list)
    buttons: list[dict[str, Any]] = Field(default_factory=list)


class VendorAppRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    app_uid: str
    name: str
    status: str
    access_token: str
    widgets_json: list[dict[str, Any]]
    buttons_json: list[dict[str, Any]]


def issue_vendor_jwt(*, app_uid: str, tenant_id: UUID, jti: str | None = None) -> str:
    settings = get_settings()
    now = int(datetime.now(UTC).timestamp())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": app_uid,
        "tid": str(tenant_id),
        "jti": jti or str(uuid7()),
        "iat": now,
        "exp": now + 300,
    }
    h_b64 = base64.urlsafe_b64encode(json.dumps(header).encode()).decode().rstrip("=")
    p_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(settings.vendor_jwt_secret.encode(), signing_input, hashlib.sha256).digest()
    s_b64 = base64.urlsafe_b64encode(sig).decode().rstrip("=")
    return f"{h_b64}.{p_b64}.{s_b64}"


async def verify_vendor_jwt_with_jti(
    pool: AsyncConnectionPool[AsyncConnection],
    token: str,
) -> tuple[str, UUID]:
    settings = get_settings()
    parts = token.split(".")
    if len(parts) != 3:
        raise PermissionDeniedError("Invalid Vendor JWT format")
    h_b64, p_b64, s_b64 = parts
    expected_sig = hmac.new(
        settings.vendor_jwt_secret.encode(),
        f"{h_b64}.{p_b64}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    actual_sig = base64.urlsafe_b64decode(s_b64 + "=" * (-len(s_b64) % 4))
    if not hmac.compare_digest(expected_sig, actual_sig):
        raise PermissionDeniedError("Invalid Vendor JWT signature")

    payload: dict[str, Any] = json.loads(
        base64.urlsafe_b64decode(p_b64 + "=" * (-len(p_b64) % 4)).decode()
    )
    if int(payload.get("exp", 0)) < int(datetime.now(UTC).timestamp()):
        raise PermissionDeniedError("Vendor JWT expired")

    jti = str(payload["jti"])
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            """
            INSERT INTO vendor_jti_nonces (jti, expires_at)
            VALUES (%s, %s)
            ON CONFLICT (jti) DO NOTHING
            RETURNING jti
            """,
            (jti, datetime.now(UTC) + timedelta(minutes=10)),
        )
        if await cur.fetchone() is None:
            raise PermissionDeniedError("Vendor JWT JTI replay detected")

    return str(payload["sub"]), UUID(str(payload["tid"]))


vendor_router = APIRouter(prefix="/api/vendor/1.0", tags=["vendor1.0"])


@vendor_router.put("/apps/{app_uid}", response_model=VendorAppRead)
async def vendor_install_or_activate(
    app_uid: str,
    payload: VendorAppInstallRequest,
    request: Request,
    authorization: str = Header(...),
) -> VendorAppRead:
    pool = request.app.state.db_pool
    tok = authorization.removeprefix("Bearer ").strip()
    sub, tid = await verify_vendor_jwt_with_jti(pool, tok)
    if sub != app_uid or tid != payload.tenant_id:
        raise PermissionDeniedError("JWT subject/tenant mismatch")

    access_token = str(uuid7())
    async with tenant_tx(pool, tid) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO vendor_apps (
                id, tenant_id, app_uid, name, status, access_token, widgets_json, buttons_json
            ) VALUES (%s, %s, %s, %s, 'ACTIVE', %s, %s, %s)
            ON CONFLICT (tenant_id, app_uid) DO UPDATE
            SET status = 'ACTIVE',
                name = EXCLUDED.name,
                widgets_json = EXCLUDED.widgets_json,
                buttons_json = EXCLUDED.buttons_json
            RETURNING *
            """,
            (
                uuid7(),
                tid,
                app_uid,
                payload.name,
                access_token,
                Jsonb(payload.widgets),
                Jsonb(payload.buttons),
            ),
        )
        row = await cur.fetchone()
    assert row is not None
    return VendorAppRead.model_validate(row)


@vendor_router.delete("/apps/{app_uid}")
async def vendor_deactivate_app(
    app_uid: str,
    request: Request,
    authorization: str = Header(...),
) -> dict[str, str]:
    pool = request.app.state.db_pool
    tok = authorization.removeprefix("Bearer ").strip()
    sub, tid = await verify_vendor_jwt_with_jti(pool, tok)
    if sub != app_uid:
        raise PermissionDeniedError("JWT subject mismatch")
    async with tenant_tx(pool, tid) as conn:
        await conn.execute(
            "UPDATE vendor_apps SET status = 'SUSPENDED' WHERE tenant_id = %s AND app_uid = %s",
            (tid, app_uid),
        )
    return {"status": "SUSPENDED"}


@vendor_router.post("/context/{context_key}")
async def vendor_resolve_context(
    context_key: str,
    request: Request,
    authorization: str = Header(...),
) -> dict[str, Any]:
    pool = request.app.state.db_pool
    tok = authorization.removeprefix("Bearer ").strip()
    sub, tid = await verify_vendor_jwt_with_jti(pool, tok)
    async with tenant_tx(pool, tid) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT context_key, tenant_id, app_uid, entity_type, entity_id
            FROM vendor_context_keys
            WHERE tenant_id = %s AND context_key = %s AND app_uid = %s
            """,
            (tid, context_key, sub),
        )
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Context key not found")
    return {
        "contextKey": row["context_key"],
        "tenantId": str(row["tenant_id"]),
        "appUid": row["app_uid"],
        "entityType": row["entity_type"],
        "entityId": str(row["entity_id"]) if row["entity_id"] else None,
    }
