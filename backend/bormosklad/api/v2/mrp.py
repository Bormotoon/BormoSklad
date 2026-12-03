"""/api/v2/mrp router: processing plans, stages, production tasks, and execution."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from bormosklad.api.v2.deps import AuthDep, DbPoolDep, mask_v2_payload, require_scope
from bormosklad.core.money import MinorMoney
from bormosklad.modules.mrp.service import (
    ProcessingPlanCreate,
    ProcessingPlanRead,
    ProductionTaskRead,
    add_processing_stage,
    create_processing_plan,
    create_production_task,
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
) -> ProcessingPlanRead:
    return await create_processing_plan(pool, auth.tenant_id, payload)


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
) -> ProductionTaskRead:
    return await create_production_task(
        pool,
        auth.tenant_id,
        plan_id=payload.plan_id,
        warehouse_id=payload.warehouse_id,
        target_wh_id=payload.target_wh_id,
        organization_id=payload.organization_id,
        volume=payload.volume,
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
    mode = payload.mode if payload is not None else "weighted"
    task = await execute_production_task(pool, auth.tenant_id, task_id, mode=mode)
    return mask_v2_payload(task, can_view_cost=auth.can_view_cost)
