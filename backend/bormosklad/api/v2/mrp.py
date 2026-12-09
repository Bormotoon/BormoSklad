"""/api/v2/mrp router: processing plans, stages, production tasks, and execution."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from bormosklad.api.v2.deps import AuthDep, DbPoolDep, mask_v2_list, mask_v2_payload, require_scope
from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney
from bormosklad.modules.iam.rbac import check_employee_abac
from bormosklad.modules.mrp.service import (
    ProcessingPlanCreate,
    ProcessingPlanRead,
    ProductionTaskRead,
    add_processing_stage,
    create_processing_plan,
    create_production_task,
    list_processing_plans,
    list_production_tasks,
)
from bormosklad.services.posting import execute_production_task

router = APIRouter(prefix="/mrp", tags=["mrp"])


class StageCreateRequest(BaseModel):
    stage_order: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=255)
    labor_cost_minor: MinorMoney = Field(default=MinorMoney(0), ge=0)


class ProductionTaskCreateRequest(BaseModel):
    plan_id: UUID
    warehouse_id: UUID
    target_wh_id: UUID
    organization_id: UUID
    volume: Decimal = Field(gt=Decimal("0"))


class ExecuteTaskRequest(BaseModel):
    mode: Literal["weighted", "remap_equal"] = "weighted"


@router.get(
    "/plans",
    response_model=list[ProcessingPlanRead],
    dependencies=[Depends(require_scope("mrp:read"))],
)
@router.get(
    "/boms",
    response_model=list[ProcessingPlanRead],
    dependencies=[Depends(require_scope("mrp:read"))],
)
async def api_list_processing_plans(
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[ProcessingPlanRead] | JSONResponse:
    plans = await list_processing_plans(pool, auth.tenant_id)
    return mask_v2_list(plans, can_view_cost=auth.can_view_cost)


@router.post(
    "/plans",
    response_model=ProcessingPlanRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("mrp:write"))],
)
async def api_create_processing_plan(
    payload: ProcessingPlanCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> ProcessingPlanRead | JSONResponse:
    plan = await create_processing_plan(pool, auth.tenant_id, payload)
    return mask_v2_payload(
        plan, can_view_cost=auth.can_view_cost, status_code=status.HTTP_201_CREATED
    )


@router.post(
    "/plans/{plan_id}/stages",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("mrp:write"))],
)
async def api_add_processing_stage(
    plan_id: UUID,
    payload: StageCreateRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> dict[str, str]:
    sid = await add_processing_stage(
        pool,
        auth.tenant_id,
        plan_id=plan_id,
        stage_order=payload.stage_order,
        name=payload.name,
        labor_cost_minor=payload.labor_cost_minor,
    )
    return {"id": str(sid)}


@router.get(
    "/tasks",
    response_model=list[ProductionTaskRead],
    dependencies=[Depends(require_scope("mrp:read"))],
)
@router.get(
    "/production-orders",
    response_model=list[ProductionTaskRead],
    dependencies=[Depends(require_scope("mrp:read"))],
)
async def api_list_production_tasks(
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[ProductionTaskRead] | JSONResponse:
    allowed_wh: list[UUID] | None = None
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            emp = await check_employee_abac(
                conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
            )
            if emp.allowed_warehouse_ids:
                allowed_wh = emp.allowed_warehouse_ids
    tasks = await list_production_tasks(pool, auth.tenant_id, allowed_warehouse_ids=allowed_wh)
    return mask_v2_list(tasks, can_view_cost=auth.can_view_cost)


@router.post(
    "/tasks",
    response_model=ProductionTaskRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("mrp:write"))],
)
async def api_create_production_task(
    payload: ProductionTaskCreateRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> ProductionTaskRead | JSONResponse:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=payload.warehouse_id,
            )
            if payload.target_wh_id != payload.warehouse_id:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=payload.target_wh_id,
                )
    task = await create_production_task(
        pool,
        auth.tenant_id,
        plan_id=payload.plan_id,
        warehouse_id=payload.warehouse_id,
        target_wh_id=payload.target_wh_id,
        organization_id=payload.organization_id,
        volume=payload.volume,
    )
    return mask_v2_payload(
        task, can_view_cost=auth.can_view_cost, status_code=status.HTTP_201_CREATED
    )


@router.post(
    "/tasks/{task_id}/execute",
    response_model=ProductionTaskRead,
    dependencies=[Depends(require_scope("mrp:write"))],
)
async def api_execute_production_task(
    task_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
    payload: ExecuteTaskRequest | None = None,
) -> ProductionTaskRead | JSONResponse:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            cur = await conn.execute(
                "SELECT warehouse_id, target_wh_id "
                "FROM production_tasks WHERE tenant_id = %s AND id = %s",
                (auth.tenant_id, task_id),
            )
            row = await cur.fetchone()
            if row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Production task not found"
                )
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=row[0],
            )
            if row[1] != row[0]:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=row[1],
                )
    mode = payload.mode if payload is not None else "weighted"
    task = await execute_production_task(pool, auth.tenant_id, task_id, mode=mode)
    return mask_v2_payload(task, can_view_cost=auth.can_view_cost)
