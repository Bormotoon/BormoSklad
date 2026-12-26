"""Min-Max reordering rules, draft replenishment, and FEFO/slot-sorted Wave Picking."""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

import sqlalchemy as sa
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.money import Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.inventory.tables import reorder_rules_table

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

ReorderRoute = Literal["BUY", "MOVE", "MANUFACTURE"]


class ReorderRuleCreate(BaseModel):
    warehouse_id: UUID
    assortment_id: UUID
    min_qty: Qty = Field(ge=Decimal("0"))
    max_qty: Qty = Field(ge=Decimal("0"))
    multiple_qty: Qty = Field(default=Qty(Decimal("1")), gt=Decimal("0"))
    lead_time_days: int = Field(default=1, ge=0)
    route: ReorderRoute = "BUY"
    preferred_counterparty_id: UUID | None = None
    source_warehouse_id: UUID | None = None
    plan_id: UUID | None = None
    active: bool = True


class ReorderRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    warehouse_id: UUID
    assortment_id: UUID
    min_qty: Decimal
    max_qty: Decimal
    multiple_qty: Decimal
    lead_time_days: int
    route: ReorderRoute
    preferred_counterparty_id: UUID | None
    source_warehouse_id: UUID | None
    plan_id: UUID | None
    active: bool


class ReorderEvaluationItem(BaseModel):
    rule_id: UUID
    warehouse_id: UUID
    assortment_id: UUID
    available_qty: Decimal
    min_qty: Decimal
    max_qty: Decimal
    multiple_qty: Decimal
    order_qty: Decimal
    route: ReorderRoute
    preferred_counterparty_id: UUID | None = None
    source_warehouse_id: UUID | None = None
    plan_id: UUID | None = None
    created_draft_id: UUID | None = None


class WavePickLine(BaseModel):
    warehouse_id: UUID
    assortment_id: UUID
    assortment_name: str
    lot_id: UUID | None = None
    slot_id: UUID | None = None
    zone_name: str = ""
    sort_order: int = 0
    slot_name: str = ""
    pick_qty: Decimal


async def create_reorder_rule(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: ReorderRuleCreate,
) -> ReorderRuleRead:
    if payload.max_qty < payload.min_qty:
        raise ValueError("max_qty must be >= min_qty")
    rid = uuid7()
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(reorder_rules_table)
            .values(
                id=rid,
                tenant_id=tenant_id,
                warehouse_id=payload.warehouse_id,
                assortment_id=payload.assortment_id,
                min_qty=payload.min_qty,
                max_qty=payload.max_qty,
                multiple_qty=payload.multiple_qty,
                lead_time_days=payload.lead_time_days,
                route=payload.route,
                preferred_counterparty_id=payload.preferred_counterparty_id,
                source_warehouse_id=payload.source_warehouse_id,
                plan_id=payload.plan_id,
                active=payload.active,
            )
            .returning(*reorder_rules_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return ReorderRuleRead.model_validate(row)


async def list_reorder_rules(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    warehouse_id: UUID | None = None,
) -> list[ReorderRuleRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(reorder_rules_table).where(reorder_rules_table.c.tenant_id == tenant_id)
        if warehouse_id is not None:
            stmt = stmt.where(reorder_rules_table.c.warehouse_id == warehouse_id)
        stmt = stmt.order_by(
            reorder_rules_table.c.warehouse_id, reorder_rules_table.c.assortment_id
        )
        rows = await fetch_all_sa(conn, stmt)
    return [ReorderRuleRead.model_validate(r) for r in rows]


async def evaluate_reorder_rules(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    warehouse_id: UUID | None = None,
    auto_create_drafts: bool = False,
) -> list[ReorderEvaluationItem]:
    """Evaluate active Min-Max rules and optionally create draft replenishment documents."""
    async with tenant_tx(pool, tenant_id) as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            wh_filter = "AND r.warehouse_id = %s" if warehouse_id is not None else ""
            params: list[object] = [tenant_id]
            if warehouse_id is not None:
                params.append(warehouse_id)
            await cur.execute(
                f"""
                SELECT
                    r.id,
                    r.warehouse_id,
                    r.assortment_id,
                    r.min_qty,
                    r.max_qty,
                    r.multiple_qty,
                    r.route,
                    r.preferred_counterparty_id,
                    r.source_warehouse_id,
                    r.plan_id,
                    COALESCE(sb.available_qty, 0) AS available_qty,
                    COALESCE(a.buy_price_minor, 0) AS buy_price_minor
                FROM reorder_rules AS r
                JOIN assortment AS a
                  ON a.tenant_id = r.tenant_id AND a.id = r.assortment_id
                LEFT JOIN stock_balances AS sb
                  ON sb.tenant_id = r.tenant_id
                 AND sb.warehouse_id = r.warehouse_id
                 AND sb.assortment_id = r.assortment_id
                WHERE r.tenant_id = %s
                  AND r.active = TRUE
                  {wh_filter}
                  AND COALESCE(sb.available_qty, 0) < r.min_qty
                ORDER BY r.warehouse_id, r.assortment_id
                """,  # noqa: S608
                tuple(params),
            )
            rows = await cur.fetchall()

        if not rows:
            return []

        # Deduct open draft orders / moves / planned production tasks to avoid duplicate drafts.
        pending_by_key: dict[tuple[UUID, UUID], Decimal] = {}
        wh_ids = list({UUID(str(r["warehouse_id"])) for r in rows})
        sku_ids = list({UUID(str(r["assortment_id"])) for r in rows})
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT
                    CASE
                        WHEN d.doc_type = 'move' THEN d.target_wh_id
                        ELSE d.warehouse_id
                    END AS wh_id,
                    dl.assortment_id,
                    SUM(dl.quantity) AS open_qty
                FROM documents AS d
                JOIN document_lines AS dl
                  ON dl.tenant_id = d.tenant_id AND dl.document_id = d.id
                WHERE d.tenant_id = %s
                  AND d.applicable = FALSE
                  AND d.deleted_at IS NULL
                  AND d.doc_type IN ('purchaseorder', 'move')
                  AND (
                    CASE WHEN d.doc_type = 'move' THEN d.target_wh_id ELSE d.warehouse_id END
                  ) = ANY(%s)
                  AND dl.assortment_id = ANY(%s)
                GROUP BY 1, 2
                """,
                (tenant_id, wh_ids, sku_ids),
            )
            for pr in await cur.fetchall():
                if pr["wh_id"] is not None:
                    key = (UUID(str(pr["wh_id"])), UUID(str(pr["assortment_id"])))
                    pending_by_key[key] = pending_by_key.get(key, Decimal("0")) + Decimal(
                        pr["open_qty"]
                    )

            # Also deduct quantities from open production_tasks (PLANNED / IN_PROGRESS).
            await cur.execute(
                """
                SELECT
                    pt.target_wh_id AS wh_id,
                    (prod->>'assortment_id')::uuid AS assortment_id,
                    SUM((prod->>'quantity')::numeric * pt.volume) AS planned_qty
                FROM production_tasks AS pt
                JOIN processing_plans AS pp
                  ON pp.tenant_id = pt.tenant_id AND pp.id = pt.plan_id
                CROSS JOIN LATERAL jsonb_array_elements(pp.products_json) AS prod
                WHERE pt.tenant_id = %s
                  AND pt.status IN ('PLANNED', 'IN_PROGRESS')
                  AND pt.target_wh_id = ANY(%s)
                  AND (prod->>'assortment_id')::uuid = ANY(%s)
                GROUP BY 1, 2
                """,
                (tenant_id, wh_ids, sku_ids),
            )
            for ptask in await cur.fetchall():
                if ptask["wh_id"] is not None and ptask["assortment_id"] is not None:
                    key = (UUID(str(ptask["wh_id"])), UUID(str(ptask["assortment_id"])))
                    pending_by_key[key] = pending_by_key.get(key, Decimal("0")) + Decimal(
                        ptask["planned_qty"]
                    )

        items: list[ReorderEvaluationItem] = []
        buy_prices: dict[UUID, int] = {}
        for r in rows:
            avail = Decimal(r["available_qty"])
            min_q = Decimal(r["min_qty"])
            max_q = Decimal(r["max_qty"])
            mult_q = Decimal(r["multiple_qty"])
            wh_id = UUID(str(r["warehouse_id"]))
            assort_id = UUID(str(r["assortment_id"]))
            pending_q = pending_by_key.get((wh_id, assort_id), Decimal("0"))
            raw_need = max_q - (avail + pending_q)
            if raw_need <= 0:
                continue
            packs = (raw_need / mult_q).to_integral_value(rounding=ROUND_CEILING)
            order_qty = packs * mult_q
            buy_prices[assort_id] = int(r["buy_price_minor"])
            items.append(
                ReorderEvaluationItem(
                    rule_id=UUID(str(r["id"])),
                    warehouse_id=wh_id,
                    assortment_id=assort_id,
                    available_qty=avail,
                    min_qty=min_q,
                    max_qty=max_q,
                    multiple_qty=mult_q,
                    order_qty=order_qty,
                    route=str(r["route"]),  # type: ignore[arg-type]
                    preferred_counterparty_id=r["preferred_counterparty_id"],
                    source_warehouse_id=r["source_warehouse_id"],
                    plan_id=r["plan_id"],
                )
            )

        if not auto_create_drafts or not items:
            return items

        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT id FROM organizations WHERE tenant_id = %s AND archived = FALSE LIMIT 1",
                (tenant_id,),
            )
            org_row = await cur.fetchone()
        if org_row is None:
            raise ValueError("No organization found for tenant to create reorder drafts")
        org_id = UUID(str(org_row["id"]))

        async def _insert_draft_doc(
            doc_type: str,
            doc_number: str,
            wh_id: UUID,
            target_wh_id: UUID | None,
            cp_id: UUID | None,
            doc_items: list[ReorderEvaluationItem],
        ) -> UUID:
            doc_id = uuid7()
            sum_minor = sum(
                int((Decimal(buy_prices[it.assortment_id]) * it.order_qty).quantize(Decimal("1")))
                for it in doc_items
            )
            await conn.execute(
                """
                INSERT INTO documents (
                    id, tenant_id, doc_type, doc_number, moment, applicable,
                    organization_id, counterparty_id, warehouse_id, target_wh_id,
                    currency_code, currency_rate, sum_minor, vat_enabled, vat_included,
                    overhead_minor, overhead_dist, reserve_mode, attributes_json,
                    shared, revision, updated_at
                ) VALUES (
                    %s, %s, %s, %s, NOW(), FALSE,
                    %s, %s, %s, %s,
                    'RUB', 1.0, %s, FALSE, TRUE,
                    0, 'price', 'NONE', '{"source": "minmax_reorder"}'::jsonb,
                    TRUE, 1, NOW()
                )
                """,
                (
                    doc_id,
                    tenant_id,
                    doc_type,
                    doc_number,
                    org_id,
                    cp_id,
                    wh_id,
                    target_wh_id,
                    sum_minor,
                ),
            )
            for idx, it in enumerate(doc_items, start=1):
                await conn.execute(
                    """
                    INSERT INTO document_lines (
                        id, tenant_id, document_id, line_no, assortment_id,
                        quantity, reserve_qty, intransit_qty, price_minor,
                        discount_bps, vat_rate, allocated_overhead_minor,
                        computed_cost_minor, has_negative_cost, tracking_codes
                    ) VALUES (
                        %s, %s, %s, %s, %s,
                        %s, 0, %s, %s,
                        0, 0, 0,
                        0, FALSE, '{}'::text[]
                    )
                    """,
                    (
                        uuid7(),
                        tenant_id,
                        doc_id,
                        idx,
                        it.assortment_id,
                        it.order_qty,
                        it.order_qty if doc_type == "purchaseorder" else Decimal("0"),
                        buy_prices[it.assortment_id],
                    ),
                )
            return doc_id

        buy_groups: dict[tuple[UUID, UUID | None], list[ReorderEvaluationItem]] = {}
        move_groups: dict[tuple[UUID, UUID], list[ReorderEvaluationItem]] = {}
        mfg_items: list[ReorderEvaluationItem] = []

        for it in items:
            if it.route == "BUY":
                buy_groups.setdefault((it.warehouse_id, it.preferred_counterparty_id), []).append(
                    it
                )
            elif it.route == "MOVE":
                src = it.source_warehouse_id or it.warehouse_id
                move_groups.setdefault((src, it.warehouse_id), []).append(it)
            else:
                mfg_items.append(it)

        for (wh_id, cp_id), grp in buy_groups.items():
            did = await _insert_draft_doc(
                "purchaseorder", f"PO-AUTO-{uuid7().hex[:6].upper()}", wh_id, None, cp_id, grp
            )
            for it in grp:
                it.created_draft_id = did

        for (src_wh, dst_wh), grp in move_groups.items():
            did = await _insert_draft_doc(
                "internalorder", f"IO-AUTO-{uuid7().hex[:6].upper()}", src_wh, dst_wh, None, grp
            )
            for it in grp:
                it.created_draft_id = did

        for it in mfg_items:
            if it.plan_id is None:
                continue
            tid = uuid7()
            await conn.execute(
                """
                INSERT INTO production_tasks (
                    id, tenant_id, plan_id, warehouse_id, target_wh_id,
                    organization_id, status, volume, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, 'PLANNED', %s, NOW())
                """,
                (
                    tid,
                    tenant_id,
                    it.plan_id,
                    it.source_warehouse_id or it.warehouse_id,
                    it.warehouse_id,
                    org_id,
                    it.order_qty,
                ),
            )
            it.created_draft_id = tid

    return items


async def build_wave_picking_list(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    document_ids: Sequence[UUID],
) -> list[WavePickLine]:
    """Aggregate order/demand lines, pick FEFO lots, and sort by warehouse zone & slot order."""
    if not document_ids:
        return []

    async with tenant_tx(pool, tenant_id) as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT
                    d.warehouse_id,
                    dl.assortment_id,
                    a.name AS assortment_name,
                    SUM(dl.quantity) AS total_qty
                FROM documents AS d
                JOIN document_lines AS dl
                  ON dl.tenant_id = d.tenant_id AND dl.document_id = d.id
                JOIN assortment AS a
                  ON a.tenant_id = dl.tenant_id AND a.id = dl.assortment_id
                WHERE d.tenant_id = %s
                  AND d.id = ANY(%s)
                  AND d.warehouse_id IS NOT NULL
                  AND d.deleted_at IS NULL
                GROUP BY d.warehouse_id, dl.assortment_id, a.name
                """,
                (tenant_id, list(document_ids)),
            )
            agg_rows = await cur.fetchall()

        # Batch-load all lot/slot balances for warehouses & items in 1 query (no N+1).
        slot_wh_ids = list({UUID(str(r["warehouse_id"])) for r in agg_rows})
        slot_sku_ids = list({UUID(str(r["assortment_id"])) for r in agg_rows})
        slots_by_wh_sku_lot: dict[tuple[UUID, UUID, UUID | None], list[dict[str, Any]]] = {}
        slots_by_wh_sku: dict[tuple[UUID, UUID], list[dict[str, Any]]] = {}
        if slot_wh_ids and slot_sku_ids:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    """
                    SELECT
                        slsb.warehouse_id,
                        slsb.assortment_id,
                        slsb.lot_id,
                        slsb.slot_id,
                        slsb.stock_qty,
                        COALESCE(ws.zone_name, '') AS zone_name,
                        COALESCE(ws.sort_order, 0) AS sort_order,
                        COALESCE(ws.name, '') AS slot_name
                    FROM stock_lot_slot_balances AS slsb
                    JOIN warehouse_slots AS ws
                      ON ws.tenant_id = slsb.tenant_id AND ws.id = slsb.slot_id
                    WHERE slsb.tenant_id = %s
                      AND slsb.warehouse_id = ANY(%s)
                      AND slsb.assortment_id = ANY(%s)
                      AND slsb.stock_qty > 0
                    ORDER BY ws.zone_name ASC, ws.sort_order ASC, ws.name ASC
                    """,
                    (tenant_id, slot_wh_ids, slot_sku_ids),
                )
                for sr in await cur.fetchall():
                    s_wh = UUID(str(sr["warehouse_id"]))
                    s_sku = UUID(str(sr["assortment_id"]))
                    s_lot = UUID(str(sr["lot_id"])) if sr["lot_id"] is not None else None
                    slots_by_wh_sku_lot.setdefault((s_wh, s_sku, s_lot), []).append(sr)
                    slots_by_wh_sku.setdefault((s_wh, s_sku), []).append(sr)

        # Batch-load open FEFO/FIFO cost layers for all (wh_id, sku_id) in 1 query (no N+1).
        layers_by_wh_sku: dict[tuple[UUID, UUID], list[dict[str, Any]]] = {}
        if slot_wh_ids and slot_sku_ids:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    """
                    SELECT warehouse_id, assortment_id, lot_id, remaining_qty
                    FROM fifo_cost_layers
                    WHERE tenant_id = %s
                      AND warehouse_id = ANY(%s)
                      AND assortment_id = ANY(%s)
                      AND remaining_qty > 0
                    ORDER BY warehouse_id, assortment_id,
                             expiry_date ASC NULLS LAST, receipt_moment ASC, source_ledger_seq ASC
                    """,
                    (tenant_id, slot_wh_ids, slot_sku_ids),
                )
                for lr in await cur.fetchall():
                    lkey = (UUID(str(lr["warehouse_id"])), UUID(str(lr["assortment_id"])))
                    layers_by_wh_sku.setdefault(lkey, []).append(lr)

        wave_lines: list[WavePickLine] = []
        for row in agg_rows:
            wh_id = UUID(str(row["warehouse_id"]))
            item_id = UUID(str(row["assortment_id"]))
            item_name = str(row["assortment_name"])
            total_qty = Decimal(row["total_qty"])

            remaining_req = total_qty
            lot_picks: list[tuple[UUID | None, Decimal]] = []
            for lr in layers_by_wh_sku.get((wh_id, item_id), []):
                if remaining_req <= Decimal("0"):
                    break
                avail_layer = Decimal(lr["remaining_qty"])
                take_layer = min(remaining_req, avail_layer)
                if take_layer > Decimal("0"):
                    lot_id_val = UUID(str(lr["lot_id"])) if lr["lot_id"] is not None else None
                    lot_picks.append((lot_id_val, take_layer))
                    remaining_req -= take_layer
            if remaining_req > Decimal("0"):
                lot_picks.append((None, remaining_req))
            if not lot_picks:
                lot_picks = [(None, total_qty)]

            for lot_id, pick_qty in lot_picks:
                slot_rows = (
                    slots_by_wh_sku_lot.get((wh_id, item_id, lot_id), [])
                    if lot_id is not None
                    else slots_by_wh_sku.get((wh_id, item_id), [])
                )

                if not slot_rows:
                    wave_lines.append(
                        WavePickLine(
                            warehouse_id=wh_id,
                            assortment_id=item_id,
                            assortment_name=item_name,
                            lot_id=lot_id,
                            pick_qty=pick_qty,
                        )
                    )
                    continue

                rem = pick_qty
                for sr in slot_rows:
                    if rem <= 0:
                        break
                    take = min(rem, Decimal(sr["stock_qty"]))
                    wave_lines.append(
                        WavePickLine(
                            warehouse_id=wh_id,
                            assortment_id=item_id,
                            assortment_name=item_name,
                            lot_id=lot_id,
                            slot_id=UUID(str(sr["slot_id"])),
                            zone_name=str(sr["zone_name"]),
                            sort_order=int(sr["sort_order"]),
                            slot_name=str(sr["slot_name"]),
                            pick_qty=take,
                        )
                    )
                    rem -= take
                if rem > 0:
                    wave_lines.append(
                        WavePickLine(
                            warehouse_id=wh_id,
                            assortment_id=item_id,
                            assortment_name=item_name,
                            lot_id=lot_id,
                            pick_qty=rem,
                        )
                    )

    wave_lines.sort(key=lambda x: (x.zone_name, x.sort_order, x.slot_name, x.assortment_name))
    return wave_lines
