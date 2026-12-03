"""Integration tests for Phase 4: MRP, TSD inventory count, automation scenarios, OLAP."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, OrganizationCreate, WarehouseCreate
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_organization,
    create_warehouse,
)
from bormosklad.modules.docs.scenarios import (
    ScenarioCreate,
    create_scenario,
    run_matching_scenarios,
)
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.inventory.inventory_count import (
    CountedSlotItem,
    compute_inventory_discrepancies,
)
from bormosklad.modules.mrp.service import (
    ProcessingMaterialItem,
    ProcessingPlanCreate,
    ProcessingProductItem,
    add_processing_stage,
    allocate_processing_output_costs,
    create_processing_plan,
    create_production_task,
)
from bormosklad.modules.reporting.olap import build_olap_profit_mart
from bormosklad.services.posting import create_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_phase4_mrp_inventory_scenarios_and_olap(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    # Pure cost allocation checks (Remap equal-cost vs weighted)
    eq_costs = allocate_processing_output_costs(
        MinorMoney(100_0000),
        MinorMoney(20_0000),
        [Decimal("2"), Decimal("1")],
        [1, 1],
        mode="remap_equal",
    )
    assert sum(eq_costs) == 120_0000
    assert eq_costs == [80_0000, 40_0000]

    w_costs = allocate_processing_output_costs(
        MinorMoney(100_0000),
        MinorMoney(0),
        [Decimal("1"), Decimal("1")],
        [75, 25],
        mode="weighted",
    )
    assert w_costs == [75_0000, 25_0000]

    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-p4-{uuid7().hex[:8]}", name="Phase4 Tenant"),
    )
    try:
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="MRP WH"))
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org P4"))
        raw = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Flour"))
        fin = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Bread"))

        # P4-01: Processing plan + stage + production task
        plan = await create_processing_plan(
            app_pool,
            tenant.id,
            ProcessingPlanCreate(
                name="Bake Bread",
                materials=[
                    ProcessingMaterialItem(assortment_id=raw.id, quantity=Qty(Decimal("2")))
                ],
                products=[
                    ProcessingProductItem(
                        assortment_id=fin.id, quantity=Qty(Decimal("1")), cost_weight=100
                    )
                ],
                processing_overhead_minor=MinorMoney(15_0000),
            ),
        )
        await add_processing_stage(
            app_pool, tenant.id, plan_id=plan.id, stage_order=1, name="Baking"
        )
        task = await create_production_task(
            app_pool,
            tenant.id,
            plan_id=plan.id,
            warehouse_id=wh.id,
            target_wh_id=wh.id,
            organization_id=org.id,
            volume=Decimal("10"),
        )
        assert task.status == "PLANNED"

        # P4-02: Inventory count & automation scenarios
        t0 = datetime.now(UTC) - timedelta(days=1)
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="P4-SUP-1",
                moment=t0,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=raw.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(50_0000),
                    )
                ],
            ),
        )
        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="P4-DEM-1",
                moment=t0 + timedelta(hours=1),
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=raw.id,
                        quantity=Qty(Decimal("3")),
                        price_minor=MinorMoney(120_0000),
                    )
                ],
            ),
        )

        diffs = await compute_inventory_discrepancies(
            app_pool,
            tenant.id,
            wh.id,
            [CountedSlotItem(assortment_id=raw.id, counted_qty=Decimal("9"))],
        )
        assert diffs[0].expected_qty == Decimal("7.000000")
        assert diffs[0].delta_qty == Decimal("2.000000")
        assert diffs[0].action == "enter"

        await create_scenario(
            app_pool,
            tenant.id,
            ScenarioCreate(
                name="High Value Alert",
                trigger_doc_type="demand",
                trigger_event="POST",
                condition_expr="sum_minor >= 1000000",
                action_type="LOG_AUDIT",
            ),
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            triggered = await run_matching_scenarios(
                conn,
                tenant_id=tenant.id,
                doc_type="demand",
                event="POST",
                context={"sum_minor": 360_0000},
            )
            assert triggered == ["High Value Alert:LOG_AUDIT"]

        # P4-03: OLAP profit mart
        mart = await build_olap_profit_mart(
            app_pool,
            tenant.id,
            t0 - timedelta(days=1),
            datetime.now(UTC) + timedelta(days=1),
        )
        assert len(mart) == 1
        assert mart[0]["revenue_minor"] == 360_0000
        assert mart[0]["cogs_minor"] == 150_0000
        assert mart[0]["profit_minor"] == 210_0000
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM automation_scenarios WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM production_tasks WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM processing_stages WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM processing_plans WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
