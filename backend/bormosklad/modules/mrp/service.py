"""Light manufacturing (MRP): processing plans, stages, production tasks, and cost allocation."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from decimal import Decimal  # noqa: TC003
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID  # noqa: TC003

import bormosklad_core
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty, qty_to_scaled_int
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


class ProcessingMaterialItem(BaseModel):
    assortment_id: UUID
    quantity: Qty


class ProcessingProductItem(BaseModel):
    assortment_id: UUID
    quantity: Qty
    cost_weight: int = Field(default=100, ge=1)


class ProcessingPlanCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    code: str | None = None
    materials: list[ProcessingMaterialItem] = Field(default_factory=list)
    products: list[ProcessingProductItem] = Field(default_factory=list)
    processing_overhead_minor: MinorMoney = Field(default=MinorMoney(0), ge=0)


class ProcessingPlanRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    code: str | None
    materials_json: list[dict[str, Any]]
    products_json: list[dict[str, Any]]
    processing_overhead_minor: MinorMoney
    archived: bool


class ProductionTaskRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    plan_id: UUID
    warehouse_id: UUID
    target_wh_id: UUID
    organization_id: UUID
    status: str
    volume: Decimal
    created_at: datetime


def allocate_processing_output_costs(
    total_input_cost_minor: MinorMoney,
    overhead_minor: MinorMoney,
    output_qtys: list[Decimal],
    weight_coeffs: list[int],
    *,
    mode: Literal["remap_equal", "weighted"] = "weighted",
) -> list[MinorMoney]:
    """Distribute material + overhead cost across multi-product processing outputs.

    - `remap_equal`: MoySklad Remap 1.2 compat (equal unit cost across outputs, weighted by qty).
    - `weighted`: distributes by explicit `weight_coeffs` from the processing plan.
    """
    total_cost = int(total_input_cost_minor) + int(overhead_minor)
    if not output_qtys:
        return []
    if mode == "remap_equal":
        weights = [max(1, qty_to_scaled_int(q)) for q in output_qtys]
    else:
        if len(weight_coeffs) != len(output_qtys):
            raise ValueError(
                f"weight_coeffs length ({len(weight_coeffs)}) must match "
                f"output_qtys length ({len(output_qtys)})"
            )
        weights = [max(1, w) for w in weight_coeffs]

    allocated = bormosklad_core.allocate_overhead_largest_remainder(total_cost, weights)
    return [MinorMoney(v) for v in allocated]


async def list_processing_plans(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> list[ProcessingPlanRead]:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT * FROM processing_plans
            WHERE tenant_id = %s AND archived = FALSE
            ORDER BY name ASC
            """,
            (tenant_id,),
        )
        rows = await cur.fetchall()
    return [ProcessingPlanRead.model_validate(r) for r in rows]


async def list_production_tasks(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    allowed_warehouse_ids: Sequence[UUID] | None = None,
) -> list[ProductionTaskRead]:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT * FROM production_tasks
            WHERE tenant_id = %s
              AND (%s::uuid[] IS NULL OR warehouse_id = ANY(%s))
            ORDER BY created_at DESC
            """,
            (
                tenant_id,
                list(allowed_warehouse_ids) if allowed_warehouse_ids is not None else None,
                list(allowed_warehouse_ids) if allowed_warehouse_ids is not None else [],
            ),
        )
        rows = await cur.fetchall()
    return [ProductionTaskRead.model_validate(r) for r in rows]


async def create_processing_plan(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: ProcessingPlanCreate,
) -> ProcessingPlanRead:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO processing_plans (
                id, tenant_id, name, code, materials_json, products_json, processing_overhead_minor
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                uuid7(),
                tenant_id,
                payload.name,
                payload.code,
                Jsonb([m.model_dump(mode="json") for m in payload.materials]),
                Jsonb([p.model_dump(mode="json") for p in payload.products]),
                payload.processing_overhead_minor,
            ),
        )
        row = await cur.fetchone()
    assert row is not None
    return ProcessingPlanRead.model_validate(row)


async def add_processing_stage(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    plan_id: UUID,
    stage_order: int,
    name: str,
    labor_cost_minor: MinorMoney | None = None,
) -> UUID:
    eff_labor = labor_cost_minor if labor_cost_minor is not None else MinorMoney(0)
    sid = uuid7()
    async with tenant_tx(pool, tenant_id) as conn:
        await conn.execute(
            """
            INSERT INTO processing_stages (
                id, tenant_id, plan_id, stage_order, name, labor_cost_minor
            ) VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (sid, tenant_id, plan_id, stage_order, name, eff_labor),
        )
    return sid


async def create_production_task(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    plan_id: UUID,
    warehouse_id: UUID,
    target_wh_id: UUID,
    organization_id: UUID,
    volume: Decimal,
) -> ProductionTaskRead:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO production_tasks (
                id, tenant_id, plan_id, warehouse_id, target_wh_id, organization_id, volume
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (uuid7(), tenant_id, plan_id, warehouse_id, target_wh_id, organization_id, volume),
        )
        row = await cur.fetchone()
    assert row is not None
    return ProductionTaskRead.model_validate(row)


async def get_production_task_bundle_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    task_id: UUID,
) -> tuple[ProductionTaskRead, ProcessingPlanRead, MinorMoney] | None:
    """Lock production task `FOR UPDATE` and load its plan + total stage labor cost."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT * FROM production_tasks
            WHERE tenant_id = %s AND id = %s
            FOR UPDATE
            """,
            (tenant_id, task_id),
        )
        t_row = await cur.fetchone()
        if t_row is None:
            return None
        task = ProductionTaskRead.model_validate(t_row)

        await cur.execute(
            """
            SELECT * FROM processing_plans
            WHERE tenant_id = %s AND id = %s
            """,
            (tenant_id, task.plan_id),
        )
        p_row = await cur.fetchone()
        assert p_row is not None
        plan = ProcessingPlanRead.model_validate(p_row)

        await cur.execute(
            """
            SELECT COALESCE(SUM(labor_cost_minor), 0) AS labor_sum
            FROM processing_stages
            WHERE tenant_id = %s AND plan_id = %s
            """,
            (tenant_id, task.plan_id),
        )
        s_row = await cur.fetchone()
        labor_sum = MinorMoney(int(s_row["labor_sum"])) if s_row is not None else MinorMoney(0)
    return task, plan, labor_sum


async def mark_production_task_done_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    task_id: UUID,
) -> ProductionTaskRead:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            UPDATE production_tasks
            SET status = 'DONE'
            WHERE tenant_id = %s AND id = %s
            RETURNING *
            """,
            (tenant_id, task_id),
        )
        row = await cur.fetchone()
    assert row is not None
    return ProductionTaskRead.model_validate(row)
