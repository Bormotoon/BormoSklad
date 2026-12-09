"""Vendor API 1.0: JWT + JTI replay protection, app lifecycle, and context keys."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.config import get_settings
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
    try:
        header: dict[str, Any] = json.loads(
            base64.urlsafe_b64decode(h_b64 + "=" * (-len(h_b64) % 4)).decode()
        )
    except Exception as exc:
        raise PermissionDeniedError("Invalid Vendor JWT header") from exc
    if header.get("alg") != "HS256":
        raise PermissionDeniedError("Unsupported Vendor JWT algorithm")

    expected_sig = hmac.new(
        settings.vendor_jwt_secret.encode(),
        f"{h_b64}.{p_b64}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    try:
        actual_sig = base64.urlsafe_b64decode(s_b64 + "=" * (-len(s_b64) % 4))
    except (ValueError, TypeError) as exc:
        raise PermissionDeniedError("Invalid Vendor JWT signature encoding") from exc
    if not hmac.compare_digest(expected_sig, actual_sig):
        raise PermissionDeniedError("Invalid Vendor JWT signature")

    try:
        payload: dict[str, Any] = json.loads(
            base64.urlsafe_b64decode(p_b64 + "=" * (-len(p_b64) % 4)).decode()
        )
        exp_ts = int(payload.get("exp", 0))
    except (ValueError, TypeError) as exc:
        raise PermissionDeniedError("Invalid Vendor JWT payload") from exc

    now_dt = datetime.now(UTC)
    now_ts = int(now_dt.timestamp())
    if exp_ts < now_ts:
        raise PermissionDeniedError("Vendor JWT expired")
    if exp_ts - now_ts > 3600:
        raise PermissionDeniedError("Vendor JWT lifetime exceeds 1 hour")

    try:
        jti_raw = payload["jti"]
        sub_raw = payload["sub"]
        tid_raw = payload["tid"]
        if not jti_raw or not sub_raw:
            raise KeyError("empty claim")
        jti = str(jti_raw)
        sub = str(sub_raw)
        tid = UUID(str(tid_raw))
    except (ValueError, KeyError, TypeError) as exc:
        raise PermissionDeniedError("Invalid Vendor JWT claims") from exc

    nonce_expires_at = max(now_dt + timedelta(minutes=10), datetime.fromtimestamp(exp_ts, tz=UTC))
    async with pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM vendor_jti_nonces WHERE expires_at <= NOW()")
        cur = await conn.execute(
            """
            INSERT INTO vendor_jti_nonces (jti, expires_at)
            VALUES (%s, %s)
            ON CONFLICT (jti) DO NOTHING
            RETURNING jti
            """,
            (jti, nonce_expires_at),
        )
        if await cur.fetchone() is None:
            raise PermissionDeniedError("Vendor JWT JTI replay detected")

    return sub, tid
