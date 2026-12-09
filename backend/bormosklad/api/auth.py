"""Authentication & scoped token utilities for /api/v2/ and /api/remap/1.2/."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from bormosklad.core.config import get_settings
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import AuthenticationError
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@dataclass(frozen=True, slots=True)
class AuthContext:
    tenant_id: UUID
    actor_id: UUID | None
    can_view_cost: bool
    scopes: tuple[str, ...]
    token_id: str
    exp: int = 0


def issue_scoped_token(
    *,
    tenant_id: UUID,
    actor_id: UUID | None = None,
    can_view_cost: bool = True,
    scopes: tuple[str, ...] = ("*",),
    ttl_seconds: int = 86_400,
    token_id: str | None = None,
) -> str:
    """Issue an HMAC-SHA256 signed scoped bearer token."""
    settings = get_settings()
    exp = int((datetime.now(UTC) + timedelta(seconds=ttl_seconds)).timestamp())
    payload = {
        "tid": str(tenant_id),
        "aid": str(actor_id) if actor_id else None,
        "cvc": can_view_cost,
        "scp": list(scopes),
        "jti": token_id or str(uuid7()),
        "exp": exp,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(
        settings.secret_key.encode("utf-8"), b64.encode("ascii"), hashlib.sha256
    ).hexdigest()
    return f"{b64}.{sig}"


def verify_scoped_token(token: str) -> AuthContext:
    """Verify an HMAC-SHA256 signed scoped bearer token."""
    settings = get_settings()
    parts = token.split(".", 1)
    if len(parts) != 2:
        raise AuthenticationError("Invalid bearer token format")
    b64, sig = parts
    expected_sig = hmac.new(
        settings.secret_key.encode("utf-8"),
        b64.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        raise AuthenticationError("Invalid bearer token signature")

    padded = b64 + "=" * (-len(b64) % 4)
    try:
        data: dict[str, Any] = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        exp = int(data.get("exp", 0))
        tenant_id = UUID(str(data["tid"]))
        actor_id = UUID(str(data["aid"])) if data.get("aid") else None
    except Exception as exc:
        raise AuthenticationError("Malformed bearer token payload") from exc

    if exp < int(datetime.now(UTC).timestamp()):
        raise AuthenticationError("Bearer token expired")

    raw_scp = data.get("scp")
    scopes = tuple(str(s) for s in cast("list[Any]", raw_scp)) if isinstance(raw_scp, list) else ()
    return AuthContext(
        tenant_id=tenant_id,
        actor_id=actor_id,
        can_view_cost=bool(data.get("cvc", False)),
        scopes=scopes,
        token_id=str(data.get("jti", "unknown")),
        exp=exp,
    )


async def is_token_revoked(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    jti: str,
) -> bool:
    """Check if a token JTI has been revoked in PostgreSQL."""
    async with tenant_tx(pool, tenant_id) as conn:
        cur = await conn.execute(
            "SELECT 1 FROM revoked_tokens WHERE jti = %s AND expires_at > NOW()",
            (jti,),
        )
        return await cur.fetchone() is not None


async def revoke_token(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    jti: str,
    expires_at: datetime,
) -> None:
    """Persist token revocation in PostgreSQL and prune expired rows."""
    async with tenant_tx(pool, tenant_id) as conn:
        await conn.execute(
            "DELETE FROM revoked_tokens WHERE expires_at <= NOW()",
        )
        await conn.execute(
            """
            INSERT INTO revoked_tokens (jti, tenant_id, expires_at)
            VALUES (%s, %s, %s)
            ON CONFLICT (jti) DO NOTHING
            """,
            (jti, tenant_id, expires_at),
        )


async def rotate_active_remap_token(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    subject_key: str,
    new_jti: str,
    new_expires_at: datetime,
) -> None:
    """Revoke any previously active Remap token for subject_key and record the new one."""
    async with tenant_tx(pool, tenant_id) as conn:
        await conn.execute("DELETE FROM revoked_tokens WHERE expires_at <= NOW()")
        cur = await conn.execute(
            """
            SELECT jti, expires_at
            FROM active_remap_tokens
            WHERE tenant_id = %s AND subject_key = %s
            FOR UPDATE
            """,
            (tenant_id, subject_key),
        )
        prev = await cur.fetchone()
        if prev is not None and prev[0] != new_jti:
            await conn.execute(
                """
                INSERT INTO revoked_tokens (jti, tenant_id, expires_at)
                VALUES (%s, %s, %s)
                ON CONFLICT (jti) DO NOTHING
                """,
                (prev[0], tenant_id, prev[1]),
            )
        await conn.execute(
            """
            INSERT INTO active_remap_tokens (subject_key, tenant_id, jti, expires_at)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (tenant_id, subject_key) DO UPDATE
            SET jti = EXCLUDED.jti, expires_at = EXCLUDED.expires_at
            """,
            (subject_key, tenant_id, new_jti, new_expires_at),
        )
