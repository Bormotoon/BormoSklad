"""Authentication & scoped token utilities for /api/v2/ and /api/remap/1.2/."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from bormosklad.core.config import get_settings
from bormosklad.core.errors import PermissionDeniedError


@dataclass(frozen=True, slots=True)
class AuthContext:
    tenant_id: UUID
    actor_id: UUID | None
    can_view_cost: bool
    scopes: tuple[str, ...]
    token_id: str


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
        "jti": token_id or hashlib.sha256(f"{tenant_id}:{exp}".encode()).hexdigest()[:16],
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
        raise PermissionDeniedError("Invalid bearer token format")
    b64, sig = parts
    expected_sig = hmac.new(
        settings.secret_key.encode("utf-8"),
        b64.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        raise PermissionDeniedError("Invalid bearer token signature")

    padded = b64 + "=" * (-len(b64) % 4)
    try:
        data: dict[str, Any] = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except Exception as exc:
        raise PermissionDeniedError("Malformed bearer token payload") from exc

    exp = int(data.get("exp", 0))
    if exp < int(datetime.now(UTC).timestamp()):
        raise PermissionDeniedError("Bearer token expired")

    return AuthContext(
        tenant_id=UUID(str(data["tid"])),
        actor_id=UUID(str(data["aid"])) if data.get("aid") else None,
        can_view_cost=bool(data.get("cvc", True)),
        scopes=tuple(str(s) for s in data.get("scp", ["*"])),
        token_id=str(data.get("jti", "unknown")),
    )
