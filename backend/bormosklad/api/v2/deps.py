"""FastAPI dependencies for /api/v2/."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from fastapi import Depends, Header, Request

from bormosklad.api.auth import AuthContext, verify_scoped_token
from bormosklad.core.errors import PermissionDeniedError

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


def get_db_pool(request: Request) -> AsyncConnectionPool[AsyncConnection]:
    pool: AsyncConnectionPool[AsyncConnection] = request.app.state.db_pool
    return pool


def get_auth_context(
    authorization: Annotated[str | None, Header()] = None,
    x_tenant_id: Annotated[str | None, Header(alias="X-Tenant-Id")] = None,
) -> AuthContext:
    if authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        return verify_scoped_token(token)
    if x_tenant_id is not None:
        return AuthContext(
            tenant_id=UUID(x_tenant_id),
            actor_id=None,
            can_view_cost=True,
            scopes=("*",),
            token_id=f"header:{x_tenant_id}",
        )
    raise PermissionDeniedError("Missing Bearer token or X-Tenant-Id header")


DbPoolDep = Annotated["AsyncConnectionPool[AsyncConnection]", Depends(get_db_pool)]
AuthDep = Annotated[AuthContext, Depends(get_auth_context)]
