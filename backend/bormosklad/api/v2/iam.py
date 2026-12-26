"""/api/v2/iam router: tenants, departments, and scoped API tokens."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, Field

from bormosklad.api.auth import (
    AuthContext,
    is_token_revoked,
    issue_scoped_token,
    revoke_token,
    verify_scoped_token,
)
from bormosklad.api.v2.deps import AuthDep, DbPoolDep, require_scope
from bormosklad.core.config import get_settings
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import AuthenticationError, PermissionDeniedError
from bormosklad.modules.iam.rbac import (
    AuditEventRead,
    EmployeeCreate,
    EmployeeRead,
    RoleCreate,
    RoleRead,
    authenticate_employee_by_login,
    create_employee,
    create_role,
    list_audit_events,
    list_employees,
    list_roles,
    set_closed_period,
)
from bormosklad.modules.iam.schemas import (
    DepartmentCreate,
    DepartmentRead,
    TenantCreate,
    TenantRead,
)
from bormosklad.modules.iam.service import (
    create_department,
    create_tenant,
    get_tenant,
    list_departments,
)

router = APIRouter(prefix="/iam", tags=["iam"])


def _verify_admin_key(x_admin_key: str | None) -> bool:
    if not x_admin_key:
        return False
    expected = get_settings().admin_api_key
    return hmac.compare_digest(x_admin_key, expected)


def _require_admin_key(
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> None:
    if not _verify_admin_key(x_admin_key):
        raise AuthenticationError("Invalid or missing X-Admin-Key")


class TokenIssueRequest(BaseModel):
    tenant_id: UUID
    actor_id: UUID | None = None
    login: str | None = None
    password: str | None = None
    can_view_cost: bool | None = None
    scopes: list[str] | None = None
    ttl_seconds: int = Field(default=86_400, ge=60, le=2_592_000)


class TokenIssueResponse(BaseModel):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105


@router.post("/tokens/revoke", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_current_token(
    pool: DbPoolDep,
    auth: AuthDep,
) -> None:
    """Revoke the caller's current Bearer token (logout)."""
    expires_at = datetime.fromtimestamp(auth.exp, tz=UTC)
    await revoke_token(pool, auth.tenant_id, auth.token_id, expires_at)


@router.post("/tokens", response_model=TokenIssueResponse)
async def create_token(
    payload: TokenIssueRequest,
    pool: DbPoolDep,
    authorization: Annotated[str | None, Header()] = None,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> TokenIssueResponse:
    if _verify_admin_key(x_admin_key):
        tenant = await get_tenant(pool, payload.tenant_id)
        if tenant is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")
        eff_cvc = True if payload.can_view_cost is None else payload.can_view_cost
        eff_scopes = ["*"] if payload.scopes is None else payload.scopes
        token = issue_scoped_token(
            tenant_id=payload.tenant_id,
            actor_id=payload.actor_id,
            can_view_cost=eff_cvc,
            scopes=tuple(eff_scopes),
            ttl_seconds=payload.ttl_seconds,
        )
        return TokenIssueResponse(access_token=token)

    caller_auth: AuthContext | None = None
    if authorization and authorization.startswith("Bearer "):
        caller_auth = verify_scoped_token(authorization.removeprefix("Bearer ").strip())
        if await is_token_revoked(pool, caller_auth.tenant_id, caller_auth.token_id):
            raise AuthenticationError("Token was revoked")
        if caller_auth.tenant_id != payload.tenant_id:
            raise PermissionDeniedError("Cannot issue token for another tenant")
        if "*" not in caller_auth.scopes and "iam:tokens:issue" not in caller_auth.scopes:
            raise PermissionDeniedError("Missing required scope: iam:tokens:issue")
        eff_cvc = (
            caller_auth.can_view_cost if payload.can_view_cost is None else payload.can_view_cost
        )
        eff_scopes = list(caller_auth.scopes) if payload.scopes is None else payload.scopes
        if not caller_auth.can_view_cost and eff_cvc:
            raise PermissionDeniedError("Cannot escalate can_view_cost")
        if "*" not in caller_auth.scopes and not set(eff_scopes).issubset(set(caller_auth.scopes)):
            raise PermissionDeniedError("Cannot escalate scopes")
        if caller_auth.actor_id is not None:
            if payload.actor_id is not None and payload.actor_id != caller_auth.actor_id:
                raise PermissionDeniedError("Cannot impersonate another actor")
            eff_actor_id = caller_auth.actor_id
        else:
            eff_actor_id = payload.actor_id
        tenant = await get_tenant(pool, payload.tenant_id)
        if tenant is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")
        token = issue_scoped_token(
            tenant_id=payload.tenant_id,
            actor_id=eff_actor_id,
            can_view_cost=eff_cvc,
            scopes=tuple(eff_scopes),
            ttl_seconds=payload.ttl_seconds,
        )
        return TokenIssueResponse(access_token=token)

    if payload.login is not None and payload.password is not None:
        tenant = await get_tenant(pool, payload.tenant_id)
        if tenant is None:
            raise AuthenticationError("Invalid login or password")
        async with tenant_tx(pool, payload.tenant_id) as conn:
            emp, emp_can_view_cost, emp_scopes = await authenticate_employee_by_login(
                conn,
                tenant_id=payload.tenant_id,
                login=payload.login,
                password=payload.password,
            )
        eff_cvc = emp_can_view_cost if payload.can_view_cost is None else payload.can_view_cost
        eff_scopes = list(emp_scopes) if payload.scopes is None else payload.scopes
        if eff_cvc and not emp_can_view_cost:
            raise PermissionDeniedError("Cannot escalate can_view_cost")
        if "*" not in emp_scopes and not set(eff_scopes).issubset(set(emp_scopes)):
            raise PermissionDeniedError("Cannot escalate scopes")
        token = issue_scoped_token(
            tenant_id=payload.tenant_id,
            actor_id=emp.id,
            can_view_cost=eff_cvc,
            scopes=tuple(eff_scopes),
            ttl_seconds=payload.ttl_seconds,
        )
        return TokenIssueResponse(access_token=token)

    raise AuthenticationError("Authentication required to issue token")


@router.post("/tenants", response_model=TenantRead, status_code=status.HTTP_201_CREATED)
async def api_create_tenant(
    payload: TenantCreate,
    pool: DbPoolDep,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> TenantRead:
    _require_admin_key(x_admin_key)
    return await create_tenant(pool, payload)


@router.get("/tenants/{tenant_id}", response_model=TenantRead)
async def api_get_tenant(
    tenant_id: UUID,
    pool: DbPoolDep,
    x_admin_key: Annotated[str | None, Header(alias="X-Admin-Key")] = None,
) -> TenantRead:
    _require_admin_key(x_admin_key)
    tenant = await get_tenant(pool, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")
    return tenant


@router.post(
    "/departments",
    response_model=DepartmentRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("iam:write"))],
)
async def api_create_department(
    payload: DepartmentCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> DepartmentRead:
    return await create_department(pool, auth.tenant_id, payload)


@router.get(
    "/departments",
    response_model=list[DepartmentRead],
    dependencies=[Depends(require_scope("iam:read"))],
)
async def api_list_departments(pool: DbPoolDep, auth: AuthDep) -> list[DepartmentRead]:
    return await list_departments(pool, auth.tenant_id)


class ClosedPeriodRequest(BaseModel):
    doc_type: str = Field(default="*", min_length=1, max_length=64)
    closed_until: datetime


@router.get(
    "/roles",
    response_model=list[RoleRead],
    dependencies=[Depends(require_scope("iam:read"))],
)
async def api_list_roles(pool: DbPoolDep, auth: AuthDep) -> list[RoleRead]:
    return await list_roles(pool, auth.tenant_id)


@router.post(
    "/roles",
    response_model=RoleRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("iam:write"))],
)
async def api_create_role(payload: RoleCreate, pool: DbPoolDep, auth: AuthDep) -> RoleRead:
    return await create_role(pool, auth.tenant_id, payload)


@router.get(
    "/employees",
    response_model=list[EmployeeRead],
    dependencies=[Depends(require_scope("iam:read"))],
)
async def api_list_employees(pool: DbPoolDep, auth: AuthDep) -> list[EmployeeRead]:
    return await list_employees(pool, auth.tenant_id)


@router.post(
    "/employees",
    response_model=EmployeeRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("iam:write"))],
)
async def api_create_employee(
    payload: EmployeeCreate, pool: DbPoolDep, auth: AuthDep
) -> EmployeeRead:
    return await create_employee(pool, auth.tenant_id, payload)


@router.put(
    "/closed-periods",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("iam:write"))],
)
async def api_set_closed_period(
    payload: ClosedPeriodRequest, pool: DbPoolDep, auth: AuthDep
) -> None:
    await set_closed_period(pool, auth.tenant_id, payload.doc_type, payload.closed_until)


@router.get(
    "/audit",
    response_model=list[AuditEventRead],
    dependencies=[Depends(require_scope("iam:read"))],
)
async def api_list_audit(
    pool: DbPoolDep,
    auth: AuthDep,
    entity_type: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[AuditEventRead]:
    return await list_audit_events(pool, auth.tenant_id, entity_type=entity_type, limit=limit)
