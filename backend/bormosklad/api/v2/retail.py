"""/api/v2/retail router: retail stores and shifts."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from bormosklad.api.v2.deps import AuthDep, DbPoolDep, require_scope
from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney
from bormosklad.modules.iam.rbac import check_employee_abac
from bormosklad.modules.retail.service import (
    RetailShiftRead,
    RetailStoreCreate,
    RetailStoreRead,
    close_retail_shift,
    create_retail_store,
    list_retail_shifts,
    list_retail_stores,
    open_retail_shift,
)

router = APIRouter(prefix="/retail", tags=["retail"])


class OpenShiftV2Request(BaseModel):
    retail_store_id: UUID
    opening_cash_minor: MinorMoney = Field(default=MinorMoney(0), ge=0)
    sync_id: UUID | None = None


class CloseShiftV2Request(BaseModel):
    closing_cash_minor: MinorMoney = Field(ge=0)


@router.get(
    "/stores",
    response_model=list[RetailStoreRead],
    dependencies=[Depends(require_scope("retail:read"))],
)
async def api_list_retail_stores(pool: DbPoolDep, auth: AuthDep) -> list[RetailStoreRead]:
    allowed_wh: list[UUID] | None = None
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            emp = await check_employee_abac(
                conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
            )
            if emp.allowed_warehouse_ids:
                allowed_wh = emp.allowed_warehouse_ids
    return await list_retail_stores(pool, auth.tenant_id, allowed_warehouse_ids=allowed_wh)


@router.post(
    "/stores",
    response_model=RetailStoreRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("retail:write"))],
)
async def api_create_retail_store(
    payload: RetailStoreCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> RetailStoreRead:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=payload.warehouse_id,
            )
    return await create_retail_store(pool, auth.tenant_id, payload)


@router.get(
    "/shifts",
    response_model=list[RetailShiftRead],
    dependencies=[Depends(require_scope("retail:read"))],
)
async def api_list_retail_shifts(
    pool: DbPoolDep,
    auth: AuthDep,
    retail_store_id: Annotated[UUID | None, Query()] = None,
) -> list[RetailShiftRead]:
    allowed_wh: list[UUID] | None = None
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            emp = await check_employee_abac(
                conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
            )
            if emp.allowed_warehouse_ids:
                allowed_wh = emp.allowed_warehouse_ids
    return await list_retail_shifts(
        pool,
        auth.tenant_id,
        retail_store_id=retail_store_id,
        allowed_warehouse_ids=allowed_wh,
    )


@router.post(
    "/shifts",
    response_model=RetailShiftRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("retail:write"))],
)
async def api_open_retail_shift(
    payload: OpenShiftV2Request,
    pool: DbPoolDep,
    auth: AuthDep,
) -> RetailShiftRead:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            cur = await conn.execute(
                "SELECT warehouse_id FROM retail_stores WHERE tenant_id = %s AND id = %s",
                (auth.tenant_id, payload.retail_store_id),
            )
            row = await cur.fetchone()
            if row is not None:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=row[0],
                )
    return await open_retail_shift(
        pool,
        auth.tenant_id,
        retail_store_id=payload.retail_store_id,
        cashier_id=auth.actor_id,
        opening_cash_minor=payload.opening_cash_minor,
        sync_id=payload.sync_id,
    )


@router.post(
    "/shifts/{shift_id}/close",
    response_model=RetailShiftRead,
    dependencies=[Depends(require_scope("retail:write"))],
)
async def api_close_retail_shift(
    shift_id: UUID,
    payload: CloseShiftV2Request,
    pool: DbPoolDep,
    auth: AuthDep,
) -> RetailShiftRead:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            cur = await conn.execute(
                """
                SELECT st.warehouse_id
                FROM retail_shifts AS rs
                JOIN retail_stores AS st
                  ON st.tenant_id = rs.tenant_id AND st.id = rs.retail_store_id
                WHERE rs.tenant_id = %s AND rs.id = %s
                """,
                (auth.tenant_id, shift_id),
            )
            row = await cur.fetchone()
            if row is not None:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=row[0],
                )
    closed = await close_retail_shift(
        pool,
        auth.tenant_id,
        shift_id=shift_id,
        closing_cash_minor=payload.closing_cash_minor,
    )
    if closed is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Retail shift not found or already closed"
        )
    return closed
