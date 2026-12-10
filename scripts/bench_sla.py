"""Reproducible SLA & performance benchmark suite (R4-24)."""

from __future__ import annotations

import asyncio
import os
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import bormosklad_core
from psycopg.conninfo import make_conninfo

from bormosklad.core.db import create_db_pool, tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, WarehouseCreate
from bormosklad.modules.catalog.service import create_assortment, create_warehouse
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.services.posting import create_document


def bench_rust_fifo_20k() -> float:
    """Measure 20,000-move FIFO batch replay latency in Rust."""
    base_ts = datetime(2026, 1, 1, tzinfo=UTC)
    moves: list[bormosklad_core.LedgerMoveInput] = []
    for i in range(20_000):
        is_in = i % 2 == 0
        moves.append(
            bormosklad_core.LedgerMoveInput(
                seq_id=i + 1,
                moment_micros=int((base_ts + timedelta(seconds=i)).timestamp() * 1_000_000),
                direction=1 if is_in else -1,
                qty_scaled=1_000_000,
                inward_unit_cost_minor=10_0000 if is_in else None,
                is_sales_return=False,
            )
        )
    t0 = time.perf_counter()
    res = bormosklad_core.replay_fifo_batch([], moves, 0, 0)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res.final_qty_scaled == 0
    return elapsed_ms


async def bench_pg18_eav_and_concurrency() -> tuple[float, str, float]:
    """Measure EAV EXPLAIN ANALYZE latency and 20-coroutine concurrent document posting."""
    admin_url = os.environ.get("DATABASE_ADMIN_URL") or make_conninfo(
        host=os.environ.get("PGHOST", "localhost"),
        port=int(os.environ.get("PGPORT", "5432")),
        dbname=os.environ.get("PGDATABASE", "bormosklad"),
        user=os.environ.get("PGUSER", "postgres"),
        password=os.environ.get("PGPASSWORD", ""),
    )
    app_url = os.environ.get("DATABASE_URL") or make_conninfo(
        host=os.environ.get("PGHOST", "localhost"),
        port=int(os.environ.get("PGPORT", "5432")),
        dbname=os.environ.get("PGDATABASE", "bormosklad"),
        user="bormosklad_app",
        password=os.environ.get("BORMOSKLAD_DB_PASSWORD", ""),
    )
    admin_pool = create_db_pool(admin_url, min_size=1, max_size=4)
    app_pool = create_db_pool(app_url, min_size=4, max_size=24)
    async with admin_pool, app_pool:
        tenant = await create_tenant(
            admin_pool,
            TenantCreate(name="Bench Corp", slug=f"bench-{uuid7().hex[-8:]}"),
        )
        t_id = tenant.id
        wh = await create_warehouse(app_pool, t_id, WarehouseCreate(name="Bench WH"))
        prod = await create_assortment(app_pool, t_id, AssortmentCreate(name="Bench SKU"))
        async with tenant_tx(app_pool, t_id) as conn:
            org_id = uuid7()
            attr_id = uuid7()
            await conn.execute(
                "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
                (org_id, t_id, "Bench Org"),
            )
            await conn.execute(
                """
                INSERT INTO attribute_definitions (id, tenant_id, entity_type, name, attr_type)
                VALUES (%s, %s, 'product', 'color', 'string')
                """,
                (attr_id, t_id),
            )
            await conn.execute(
                """
                INSERT INTO entity_attribute_index
                    (tenant_id, entity_type, entity_id, attribute_id, val_text)
                VALUES (%s, 'product', %s, %s, 'emerald')
                """,
                (t_id, prod.id, attr_id),
            )

        await create_document(
            app_pool,
            t_id,
            DocumentCreate(
                doc_type="supply",
                doc_number="BENCH-SUP",
                applicable=True,
                organization_id=org_id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=prod.id,
                        quantity=Qty(Decimal("1000")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )

        # EXPLAIN (ANALYZE, BUFFERS) on entity_attribute_index
        async with tenant_tx(app_pool, t_id) as conn, conn.cursor() as cur:
            await cur.execute(
                """
                EXPLAIN (ANALYZE, BUFFERS)
                SELECT entity_id
                FROM entity_attribute_index
                WHERE tenant_id = %s
                  AND entity_type = 'product'
                  AND attribute_id = %s
                  AND val_text = 'emerald'
                """,
                (t_id, attr_id),
            )
            plan_lines = [r[0] for r in await cur.fetchall()]
        plan_text = "\n".join(plan_lines)
        exec_ms = 0.0
        for line in plan_lines:
            if "Execution Time:" in line:
                exec_ms = float(line.split("Execution Time:")[1].strip().split()[0])

        # 20 concurrent coroutines posting demand documents
        t0 = time.perf_counter()

        async def post_one(idx: int) -> None:
            await create_document(
                app_pool,
                t_id,
                DocumentCreate(
                    doc_type="demand",
                    doc_number=f"BENCH-DEM-{idx}",
                    applicable=True,
                    organization_id=org_id,
                    warehouse_id=wh.id,
                    positions=[
                        DocumentLineCreate(
                            assortment_id=prod.id,
                            quantity=Qty(Decimal("1")),
                            price_minor=MinorMoney(200_0000),
                        )
                    ],
                ),
            )

        await asyncio.gather(*(post_one(i) for i in range(20)))
        conc_ms = (time.perf_counter() - t0) * 1000.0
        return exec_ms, plan_text, conc_ms


def main() -> None:
    fifo_ms = bench_rust_fifo_20k()
    print(f"[SLA] Rust replay_fifo_batch (20k moves): {fifo_ms:.2f} ms")
    exec_ms, plan, conc_ms = asyncio.run(bench_pg18_eav_and_concurrency())
    print(f"[SLA] PG18 entity_attribute_index EXPLAIN execution: {exec_ms:.3f} ms")
    print(f"[SLA] 20 concurrent document postings (no deadlock): {conc_ms:.2f} ms")
    print(plan)


if __name__ == "__main__":
    main()
