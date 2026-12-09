"""FastAPI dependencies for /api/v2/."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, cast
from uuid import UUID

from fastapi import Depends, Header, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from bormosklad.api.auth import AuthContext, is_token_revoked, verify_scoped_token
from bormosklad.core.config import get_settings
from bormosklad.core.errors import AuthenticationError, PermissionDeniedError

if TYPE_CHECKING:
    from collections.abc import Callable

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

_COST_FIELDS = frozenset(
    {
        "buy_price_minor",
        "computed_cost_minor",
        "inward_unit_cost_minor",
        "total_cost_minor",
        "bundle_overhead_minor",
        "allocated_overhead_minor",
        "overhead_minor",
        "processing_overhead_minor",
        "labor_cost_minor",
        "cogs_minor",
        "profit_minor",
        "margin_bps",
        "unit_cost_minor",
    }
)


def strip_v2_cost_fields(data: Any) -> Any:
    """Recursively remove cost fields from serialized /api/v2/ payloads."""
    if isinstance(data, dict):
        typed_dict = cast("dict[str, Any]", data)
        return {
            str(k): strip_v2_cost_fields(v) for k, v in typed_dict.items() if k not in _COST_FIELDS
        }
    if isinstance(data, list):
        typed_list = cast("list[Any]", data)
        return [strip_v2_cost_fields(item) for item in typed_list]
    return data


def mask_v2_payload[T: BaseModel](
    payload: T,
    *,
    can_view_cost: bool,
    status_code: int = status.HTTP_200_OK,
) -> T | JSONResponse:
    """Return payload if can_view_cost=True, else JSONResponse with cost stripped."""
    if can_view_cost:
        return payload
    return JSONResponse(
        status_code=status_code,
        content=strip_v2_cost_fields(payload.model_dump(mode="json")),
    )


def mask_v2_list[T: BaseModel](
    items: list[T],
    *,
    can_view_cost: bool,
) -> list[T] | JSONResponse:
    """Return list directly if can_view_cost=True, else JSONResponse with cost fields stripped."""
    if can_view_cost:
        return items
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=[strip_v2_cost_fields(item.model_dump(mode="json")) for item in items],
    )


def get_db_pool(request: Request) -> AsyncConnectionPool[AsyncConnection]:
    pool: AsyncConnectionPool[AsyncConnection] = request.app.state.db_pool
    return pool


async def get_auth_context(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
) -> AuthContext:
    if authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        ctx = verify_scoped_token(token)
        pool = getattr(request.app.state, "db_pool", None)
        if pool is not None and await is_token_revoked(pool, ctx.tenant_id, ctx.token_id):
            raise AuthenticationError("Token was revoked")
        return ctx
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
    raise AuthenticationError("Missing Bearer token")


DbPoolDep = Annotated["AsyncConnectionPool[AsyncConnection]", Depends(get_db_pool)]
AuthDep = Annotated[AuthContext, Depends(get_auth_context)]


def has_scope(auth: AuthContext, required: str) -> bool:
    """Return True if auth grants wildcard '*' or the exact required scope."""
    return "*" in auth.scopes or required in auth.scopes


def require_scope(scope: str) -> Callable[[AuthDep], AuthContext]:
    """FastAPI dependency enforcing that the caller possesses `scope` (or '*')."""

    def _checker(auth: AuthDep) -> AuthContext:
        if not has_scope(auth, scope):
            raise PermissionDeniedError(f"Missing required scope: {scope}")
        return auth

    return _checker
