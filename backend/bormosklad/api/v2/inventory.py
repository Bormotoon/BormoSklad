"""/api/v2/inventory router: stock_balances and stock_ledger."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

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
from bormosklad.modules.inventory.replenishment_and_waves import (
    ReorderEvaluationItem,
    ReorderRuleCreate,
    ReorderRuleRead,
    WavePickLine,
    build_wave_picking_list,
    create_reorder_rule,
    evaluate_reorder_rules,
    list_reorder_rules,
)
from bormosklad.modules.inventory.schemas import LedgerEntryRead, StockBalanceRead
from bormosklad.modules.inventory.tables import stock_balances_table, stock_ledger_table

router = APIRouter(prefix="/inventory", tags=["inventory"])


class LedgerCursorPage(BaseModel):
    items: list[LedgerEntryRead]
    next_cursor: int | None = None
    next_cursor_moment: datetime | None = None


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
    after_moment: Annotated[datetime | None, Query()] = None,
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
        if after_moment is not None and after_seq_id is not None:
            stmt = stmt.where(
                sa.tuple_(stock_ledger_table.c.moment, stock_ledger_table.c.seq_id)
                > sa.tuple_(after_moment, after_seq_id)
            )
        elif after_moment is not None:
            stmt = stmt.where(stock_ledger_table.c.moment > after_moment)
        elif after_seq_id is not None:
            stmt = stmt.where(stock_ledger_table.c.seq_id > after_seq_id)
        stmt = stmt.order_by(
            stock_ledger_table.c.moment.asc(),
            stock_ledger_table.c.seq_id.asc(),
        ).limit(limit + 1)
        rows = await fetch_all_sa(conn, stmt)

    items = [LedgerEntryRead.model_validate(r) for r in rows[:limit]]
    has_more = len(rows) > limit and bool(items)
    next_cursor = items[-1].seq_id if has_more else None
    next_cursor_moment = items[-1].moment if has_more else None
    page = LedgerCursorPage(
        items=items,
        next_cursor=next_cursor,
        next_cursor_moment=next_cursor_moment,
    )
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


@router.get(
    "/reorder-rules",
    response_model=list[ReorderRuleRead],
    dependencies=[Depends(require_scope("inventory:read"))],
)
async def api_list_reorder_rules(
    pool: DbPoolDep,
    auth: AuthDep,
    warehouse_id: Annotated[UUID | None, Query()] = None,
) -> list[ReorderRuleRead]:
    return await list_reorder_rules(pool, auth.tenant_id, warehouse_id=warehouse_id)


@router.post(
    "/reorder-rules",
    response_model=ReorderRuleRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("inventory:write"))],
)
async def api_create_reorder_rule(
    payload: ReorderRuleCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> ReorderRuleRead:
    return await create_reorder_rule(pool, auth.tenant_id, payload)


class ReorderEvaluateRequest(BaseModel):
    warehouse_id: UUID | None = None
    auto_create_drafts: bool = False


@router.post(
    "/reorder-rules/evaluate",
    response_model=list[ReorderEvaluationItem],
    dependencies=[Depends(require_scope("inventory:write"))],
)
async def api_evaluate_reorder_rules(
    payload: ReorderEvaluateRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[ReorderEvaluationItem]:
    return await evaluate_reorder_rules(
        pool,
        auth.tenant_id,
        warehouse_id=payload.warehouse_id,
        auto_create_drafts=payload.auto_create_drafts,
    )


class WavePickingRequest(BaseModel):
    document_ids: list[UUID] = Field(min_length=1)


@router.post(
    "/wave-picking",
    response_model=list[WavePickLine],
    dependencies=[Depends(require_scope("inventory:read"))],
)
async def api_wave_picking(
    payload: WavePickingRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[WavePickLine]:
    return await build_wave_picking_list(pool, auth.tenant_id, payload.document_ids)
