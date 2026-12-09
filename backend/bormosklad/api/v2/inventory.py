"""/api/v2/inventory router: stock_balances and stock_ledger."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from bormosklad.api.v2.deps import (
    AuthDep,
    DbPoolDep,
    mask_v2_list,
    mask_v2_payload,
    require_scope,
)
from bormosklad.core.db import fetch_all_sa, tenant_tx
from bormosklad.modules.iam.rbac import check_employee_abac
from bormosklad.modules.inventory.inventory_count import (
    CountedItem,
    InventoryDiscrepancy,
    compute_inventory_discrepancies,
)
from bormosklad.modules.inventory.lots_slots import (
    WarehouseSlotCreate,
    WarehouseSlotRead,
    create_warehouse_slot,
    list_warehouse_slots,
)
from bormosklad.modules.inventory.schemas import LedgerEntryRead, StockBalanceRead
from bormosklad.modules.inventory.tables import stock_balances_table, stock_ledger_table

router = APIRouter(prefix="/inventory", tags=["inventory"])


class LedgerCursorPage(BaseModel):
    items: list[LedgerEntryRead]
    next_cursor: int | None = None


@router.get(
    "/balances",
    response_model=list[StockBalanceRead],
    dependencies=[Depends(require_scope("inventory:read"))],
)
async def api_list_balances(
    pool: DbPoolDep,
    auth: AuthDep,
    warehouse_id: Annotated[UUID | None, Query()] = None,
    assortment_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[StockBalanceRead] | JSONResponse:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        allowed_wh: list[UUID] | None = None
        if auth.actor_id is not None:
            emp = await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=warehouse_id,
            )
            if emp.allowed_warehouse_ids:
                allowed_wh = emp.allowed_warehouse_ids

        stmt = sa.select(stock_balances_table).where(
            stock_balances_table.c.tenant_id == auth.tenant_id
        )
        if warehouse_id is not None:
            stmt = stmt.where(stock_balances_table.c.warehouse_id == warehouse_id)
        elif allowed_wh is not None:
            stmt = stmt.where(
                stock_balances_table.c.warehouse_id
                == sa.any_(sa.literal(allowed_wh, sa.ARRAY(sa.Uuid)))
            )
        if assortment_id is not None:
            stmt = stmt.where(stock_balances_table.c.assortment_id == assortment_id)
        stmt = (
            stmt.order_by(
                stock_balances_table.c.warehouse_id.asc(),
                stock_balances_table.c.assortment_id.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
        rows = await fetch_all_sa(conn, stmt)
    items = [StockBalanceRead.model_validate(r) for r in rows]
    return mask_v2_list(items, can_view_cost=auth.can_view_cost)


@router.get(
    "/ledger",
    response_model=LedgerCursorPage,
    dependencies=[Depends(require_scope("inventory:read"))],
)
async def api_list_ledger(
    pool: DbPoolDep,
    auth: AuthDep,
    warehouse_id: Annotated[UUID | None, Query()] = None,
    assortment_id: Annotated[UUID | None, Query()] = None,
    after_seq_id: Annotated[int | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> LedgerCursorPage | JSONResponse:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        allowed_wh: list[UUID] | None = None
        if auth.actor_id is not None:
            emp = await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=warehouse_id,
            )
            if emp.allowed_warehouse_ids:
                allowed_wh = emp.allowed_warehouse_ids

        stmt = sa.select(stock_ledger_table).where(
            stock_ledger_table.c.tenant_id == auth.tenant_id,
            stock_ledger_table.c.is_active.is_(True),
        )
        if warehouse_id is not None:
            stmt = stmt.where(stock_ledger_table.c.warehouse_id == warehouse_id)
        elif allowed_wh is not None:
            stmt = stmt.where(
                stock_ledger_table.c.warehouse_id
                == sa.any_(sa.literal(allowed_wh, sa.ARRAY(sa.Uuid)))
            )
        if assortment_id is not None:
            stmt = stmt.where(stock_ledger_table.c.assortment_id == assortment_id)
        if after_seq_id is not None:
            stmt = stmt.where(stock_ledger_table.c.seq_id > after_seq_id)
        stmt = stmt.order_by(stock_ledger_table.c.seq_id.asc()).limit(limit + 1)
        rows = await fetch_all_sa(conn, stmt)

    items = [LedgerEntryRead.model_validate(r) for r in rows[:limit]]
    next_cursor = items[-1].seq_id if len(rows) > limit and items else None
    page = LedgerCursorPage(items=items, next_cursor=next_cursor)
    return mask_v2_payload(page, can_view_cost=auth.can_view_cost)


class InventoryCountRequest(BaseModel):
    warehouse_id: UUID
    counted_items: list[CountedItem]
    full_warehouse_count: bool = False


@router.post(
    "/slots",
    response_model=WarehouseSlotRead,
    dependencies=[Depends(require_scope("inventory:write"))],
)
async def api_create_warehouse_slot(
    payload: WarehouseSlotCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> WarehouseSlotRead:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=payload.warehouse_id,
            )
    return await create_warehouse_slot(pool, auth.tenant_id, payload)


@router.get(
    "/slots",
    response_model=list[WarehouseSlotRead],
    dependencies=[Depends(require_scope("inventory:read"))],
)
async def api_list_warehouse_slots(
    warehouse_id: Annotated[UUID, Query()],
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[WarehouseSlotRead]:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=warehouse_id,
            )
    return await list_warehouse_slots(pool, auth.tenant_id, warehouse_id)


@router.post(
    "/count",
    response_model=list[InventoryDiscrepancy],
    dependencies=[Depends(require_scope("inventory:write"))],
)
async def api_inventory_count(
    payload: InventoryCountRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[InventoryDiscrepancy] | JSONResponse:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=payload.warehouse_id,
            )
    res = await compute_inventory_discrepancies(
        pool,
        auth.tenant_id,
        payload.warehouse_id,
        payload.counted_items,
        full_warehouse_count=payload.full_warehouse_count,
    )
    if not auth.can_view_cost:
        from bormosklad.api.v2.deps import strip_v2_cost_fields

        return JSONResponse(
            content=[
                strip_v2_cost_fields(
                    {k: v for k, v in r.model_dump(mode="json").items() if k != "unit_cost_minor"}
                )
                for r in res
            ]
        )
    return res
