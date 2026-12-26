"""Vendor API 1.0 FastAPI router (/api/vendor/1.0/)."""

from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, status
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from bormosklad.api.auth import issue_scoped_token, revoke_token, verify_scoped_token
from bormosklad.core.crypto import decrypt_credentials, encrypt_credentials
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import PermissionDeniedError
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.integrations.vendor_api import (
    VendorAppInstallRequest,
    VendorAppRead,
    verify_vendor_jwt_with_jti,
)

vendor10_router = APIRouter(prefix="/api/vendor/1.0", tags=["vendor1.0"])


class VendorStatusUpdate(BaseModel):
    status: Literal[
        "INSTALLED",
        "ACTIVE",
        "SUSPENDED",
        "Activated",
        "SettingsRequired",
        "Activating",
        "Suspended",
    ]


@vendor10_router.put("/apps/{app_uid}", response_model=VendorAppRead)
@vendor10_router.put("/apps/{app_uid}/{account_id}", response_model=VendorAppRead)
async def vendor_install_or_activate(
    app_uid: str,
    payload: VendorAppInstallRequest,
    request: Request,
    authorization: Annotated[str, Header()],
    account_id: UUID | None = None,
) -> VendorAppRead:
    pool = request.app.state.db_pool
    tok = authorization.removeprefix("Bearer ").strip()
    sub, tid = await verify_vendor_jwt_with_jti(pool, tok)
    if sub != app_uid or tid != payload.tenant_id or (account_id is not None and account_id != tid):
        raise PermissionDeniedError("JWT subject/tenant mismatch")

    access_token = issue_scoped_token(
        tenant_id=tid,
        can_view_cost=False,
        scopes=("catalog:read", "docs:read", "docs:write", "inventory:read"),
        token_id=f"vendor:{app_uid}:{tid}:{uuid7()}",
    )
    stored_token = str(encrypt_credentials({"token": access_token})["_encrypted"])
    async with tenant_tx(pool, tid) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO vendor_apps (
                id, tenant_id, app_uid, name, status, access_token, widgets_json, buttons_json
            ) VALUES (%s, %s, %s, %s, 'ACTIVE', %s, %s, %s)
            ON CONFLICT (tenant_id, app_uid) DO UPDATE
            SET status = 'ACTIVE',
                name = EXCLUDED.name,
                access_token = EXCLUDED.access_token,
                widgets_json = EXCLUDED.widgets_json,
                buttons_json = EXCLUDED.buttons_json
            RETURNING *
            """,
            (
                uuid7(),
                tid,
                app_uid,
                payload.name,
                stored_token,
                Jsonb(payload.widgets),
                Jsonb(payload.buttons),
            ),
        )
        row = await cur.fetchone()
    assert row is not None
    row["access_token"] = access_token
    return VendorAppRead.model_validate(row)


@vendor10_router.put("/apps/{app_uid}/{account_id}/status")
async def vendor_update_app_status(
    app_uid: str,
    account_id: UUID,
    payload: VendorStatusUpdate,
    request: Request,
    authorization: Annotated[str, Header()],
) -> dict[str, str]:
    pool = request.app.state.db_pool
    tok = authorization.removeprefix("Bearer ").strip()
    sub, tid = await verify_vendor_jwt_with_jti(pool, tok)
    if sub != app_uid or tid != account_id:
        raise PermissionDeniedError("JWT subject/tenant mismatch")
    async with tenant_tx(pool, tid) as conn:
        await conn.execute(
            "UPDATE vendor_apps SET status = %s WHERE tenant_id = %s AND app_uid = %s",
            (payload.status, tid, app_uid),
        )
    return {"status": payload.status}


@vendor10_router.delete("/apps/{app_uid}")
@vendor10_router.delete("/apps/{app_uid}/{account_id}")
async def vendor_deactivate_app(
    app_uid: str,
    request: Request,
    authorization: Annotated[str, Header()],
    account_id: UUID | None = None,
) -> dict[str, str]:
    pool = request.app.state.db_pool
    tok = authorization.removeprefix("Bearer ").strip()
    sub, tid = await verify_vendor_jwt_with_jti(pool, tok)
    if sub != app_uid or (account_id is not None and account_id != tid):
        raise PermissionDeniedError("JWT subject mismatch")
    async with tenant_tx(pool, tid) as conn:
        cur = await conn.execute(
            """
            UPDATE vendor_apps
            SET status = 'SUSPENDED'
            WHERE tenant_id = %s AND app_uid = %s
            RETURNING access_token
            """,
            (tid, app_uid),
        )
        row = await cur.fetchone()
    if row is not None and row[0]:
        with suppress(Exception):
            raw_tok = str(row[0])
            plain_tok = (
                str(decrypt_credentials({"_encrypted": raw_tok})["token"])
                if raw_tok.startswith(("v1:", "v2:"))
                else raw_tok
            )
            ctx = verify_scoped_token(plain_tok)
            await revoke_token(pool, tid, ctx.token_id, datetime.fromtimestamp(ctx.exp, tz=UTC))
    return {"status": "SUSPENDED"}


@vendor10_router.post("/context/{context_key}")
async def vendor_resolve_context(
    context_key: str,
    request: Request,
    authorization: Annotated[str, Header()],
) -> dict[str, Any]:
    pool = request.app.state.db_pool
    tok = authorization.removeprefix("Bearer ").strip()
    sub, tid = await verify_vendor_jwt_with_jti(pool, tok)
    async with tenant_tx(pool, tid) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            DELETE FROM vendor_context_keys
            WHERE tenant_id = %s
              AND context_key = %s
              AND app_uid = %s
              AND (expires_at IS NULL OR expires_at > NOW())
            RETURNING context_key, tenant_id, app_uid, entity_type, entity_id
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
