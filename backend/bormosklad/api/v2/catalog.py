"""/api/v2/catalog router with cursor pagination."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from bormosklad.api.v2.deps import (
    AuthDep,
    DbPoolDep,
    mask_v2_payload,
    require_scope,
)
from bormosklad.core.db import fetch_all_sa, tenant_tx
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    AssortmentRead,
    AssortmentUpdate,
    CounterpartyCreate,
    CounterpartyRead,
    OrganizationCreate,
    OrganizationRead,
    WarehouseCreate,
    WarehouseRead,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_counterparty,
    create_organization,
    create_warehouse,
    get_assortment,
    list_counterparties,
    list_organizations,
    list_warehouses,
    update_assortment,
)
from bormosklad.modules.catalog.tables import assortment_table


class CursorPage[T](BaseModel):
    items: list[T]
    next_cursor: UUID | None = None


router = APIRouter(prefix="/catalog", tags=["catalog"])


@router.post(
    "/warehouses",
    response_model=WarehouseRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_warehouse(
    payload: WarehouseCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> WarehouseRead:
    return await create_warehouse(pool, auth.tenant_id, payload)


@router.get(
    "/warehouses",
    response_model=list[WarehouseRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_warehouses(pool: DbPoolDep, auth: AuthDep) -> list[WarehouseRead]:
    return await list_warehouses(pool, auth.tenant_id)


@router.post(
    "/assortment",
    response_model=AssortmentRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_assortment(
    payload: AssortmentCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> AssortmentRead | JSONResponse:
    item = await create_assortment(pool, auth.tenant_id, payload)
    return mask_v2_payload(
        item, can_view_cost=auth.can_view_cost, status_code=status.HTTP_201_CREATED
    )


@router.get(
    "/assortment",
    response_model=CursorPage[AssortmentRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_assortment(
    pool: DbPoolDep,
    auth: AuthDep,
    after_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> CursorPage[AssortmentRead] | JSONResponse:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        stmt = sa.select(assortment_table).where(
            assortment_table.c.tenant_id == auth.tenant_id,
            assortment_table.c.archived.is_(False),
        )
        if after_id is not None:
            stmt = stmt.where(assortment_table.c.id > after_id)
        stmt = stmt.order_by(assortment_table.c.id.asc()).limit(limit + 1)
        rows = await fetch_all_sa(conn, stmt)

    items = [AssortmentRead.model_validate(r) for r in rows[:limit]]
    next_cursor = items[-1].id if len(rows) > limit and items else None
    page = CursorPage(items=items, next_cursor=next_cursor)
    return mask_v2_payload(page, can_view_cost=auth.can_view_cost)


@router.get(
    "/assortment/{assortment_id}",
    response_model=AssortmentRead,
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_get_assortment(
    assortment_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> AssortmentRead | JSONResponse:
    item = await get_assortment(pool, auth.tenant_id, assortment_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assortment not found")
    return mask_v2_payload(item, can_view_cost=auth.can_view_cost)


@router.put(
    "/assortment/{assortment_id}",
    response_model=AssortmentRead,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_update_assortment(
    assortment_id: UUID,
    payload: AssortmentUpdate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> AssortmentRead | JSONResponse:
    item = await update_assortment(pool, auth.tenant_id, assortment_id, payload)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assortment not found")
    return mask_v2_payload(item, can_view_cost=auth.can_view_cost)


@router.post(
    "/counterparties",
    response_model=CounterpartyRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_counterparty(
    payload: CounterpartyCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> CounterpartyRead:
    return await create_counterparty(pool, auth.tenant_id, payload)


@router.get(
    "/counterparties",
    response_model=list[CounterpartyRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_counterparties(
    pool: DbPoolDep,
    auth: AuthDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[CounterpartyRead]:
    return await list_counterparties(pool, auth.tenant_id, limit=limit, offset=offset)


@router.post(
    "/organizations",
    response_model=OrganizationRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_organization(
    payload: OrganizationCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> OrganizationRead:
    return await create_organization(pool, auth.tenant_id, payload)


@router.get(
    "/organizations",
    response_model=list[OrganizationRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_organizations(pool: DbPoolDep, auth: AuthDep) -> list[OrganizationRead]:
    return await list_organizations(pool, auth.tenant_id)
