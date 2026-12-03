"""/api/v2/iam router: tenants, departments, and scoped API tokens."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from bormosklad.api.auth import issue_scoped_token
from bormosklad.api.v2.deps import AuthDep, DbPoolDep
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


class TokenIssueRequest(BaseModel):
    tenant_id: UUID
    actor_id: UUID | None = None
    can_view_cost: bool = True
    scopes: list[str] = Field(default_factory=lambda: ["*"])
    ttl_seconds: int = Field(default=86_400, ge=60, le=2_592_000)


class TokenIssueResponse(BaseModel):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105


@router.post("/tokens", response_model=TokenIssueResponse)
async def create_token(payload: TokenIssueRequest, pool: DbPoolDep) -> TokenIssueResponse:
    tenant = await get_tenant(pool, payload.tenant_id)
    if tenant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")
    token = issue_scoped_token(
        tenant_id=payload.tenant_id,
        actor_id=payload.actor_id,
        can_view_cost=payload.can_view_cost,
        scopes=tuple(payload.scopes),
        ttl_seconds=payload.ttl_seconds,
    )
    return TokenIssueResponse(access_token=token)


@router.post("/tenants", response_model=TenantRead, status_code=status.HTTP_201_CREATED)
async def api_create_tenant(payload: TenantCreate, pool: DbPoolDep) -> TenantRead:
    return await create_tenant(pool, payload)


@router.get("/tenants/{tenant_id}", response_model=TenantRead)
async def api_get_tenant(tenant_id: UUID, pool: DbPoolDep) -> TenantRead:
    tenant = await get_tenant(pool, tenant_id)
    if tenant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")
    return tenant


@router.post("/departments", response_model=DepartmentRead, status_code=status.HTTP_201_CREATED)
async def api_create_department(
    payload: DepartmentCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> DepartmentRead:
    return await create_department(pool, auth.tenant_id, payload)


@router.get("/departments", response_model=list[DepartmentRead])
async def api_list_departments(pool: DbPoolDep, auth: AuthDep) -> list[DepartmentRead]:
    return await list_departments(pool, auth.tenant_id)
