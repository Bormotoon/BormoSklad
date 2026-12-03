"""Document posting, unposting, bundle expansion, overhead allocation, and 3-plane reserves."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from psycopg.rows import dict_row

from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError, InsufficientStockError
from bormosklad.core.money import QTY_SCALE, MinorMoney, Qty, qty_to_scaled_int
from bormosklad.core.observability import metrics_registry
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog import repository as catalog_repo
from bormosklad.modules.costing.repository import mark_checkpoints_dirty_from
from bormosklad.modules.costing.schemas import (
    CostBalanceSnapshot,
    CostingMethod,
    PostingMoveInput,
    StockPolicy,
)
from bormosklad.modules.costing.service import calc_line_cost_minor, post_costing_moves
from bormosklad.modules.docs import repository as docs_repo
from bormosklad.modules.docs.scenarios import run_matching_scenarios
from bormosklad.modules.docs.schemas import (
    DocumentCreate,
    DocumentLineCreate,
    DocumentLineRead,
    DocumentRead,
    DocumentUpdate,
)
from bormosklad.modules.docs.service import allocate_overhead
from bormosklad.modules.iam.rbac import enforce_closed_period
from bormosklad.modules.integrations.marketplaces.state_table import bump_sync_state_in_tx
from bormosklad.modules.inventory.lots_slots import (
    upsert_lot_slot_balance,
    validate_tracking_codes,
)
from bormosklad.modules.inventory.repository import (
    append_ledger_entries,
    deactivate_document_ledger_revision,
    lock_stock_balances,
    update_stock_balances_batch,
)
from bormosklad.modules.inventory.schemas import (
    LedgerEntryCreate,
    StockBalanceRead,
    StockBalanceUpdate,
)
from bormosklad.modules.mrp.service import (
    ProductionTaskRead,
    allocate_processing_output_costs,
    get_production_task_bundle_in_tx,
    mark_production_task_done_in_tx,
)

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

INWARD_DOC_TYPES = frozenset({"supply", "enter", "salesreturn", "retailsalesreturn"})
OUTWARD_DOC_TYPES = frozenset({"demand", "loss", "purchasereturn", "retaildemand"})


async def create_document_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: DocumentCreate,
    *,
    block_reserved_shipment: bool = False,
) -> DocumentRead:
    """Create a document (idempotent by sync_id) and post it inside an existing `tenant_tx`."""
    await enforce_closed_period(
        conn, tenant_id, payload.doc_type, payload.moment or datetime.now(UTC)
    )
    if payload.sync_id is not None:
        existing = await docs_repo.get_document_by_sync_id(
            conn, tenant_id, payload.doc_type, payload.sync_id
        )
        if existing is not None:
            return existing

    doc = await docs_repo.insert_document(conn, tenant_id, payload)
    await run_matching_scenarios(
        conn,
        tenant_id=tenant_id,
        doc_type=doc.doc_type,
        event="CREATE",
        context={"doc_id": doc.id, "doc_type": doc.doc_type, "sum_minor": doc.sum_minor},
    )
    if payload.applicable:
        await post_document_in_tx(
            conn,
            tenant_id,
            doc,
            block_reserved_shipment=block_reserved_shipment,
        )
        refreshed = await docs_repo.get_document_by_id(conn, tenant_id, doc.id)
        assert refreshed is not None
        return refreshed
    return doc


async def create_document(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: DocumentCreate,
    *,
    block_reserved_shipment: bool = False,
) -> DocumentRead:
    """Create a document (idempotent by sync_id) and post it if `applicable=True`."""
    async with tenant_tx(pool, tenant_id) as conn:
        return await create_document_in_tx(
            conn,
            tenant_id,
            payload,
            block_reserved_shipment=block_reserved_shipment,
        )


async def update_document_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
    payload: DocumentUpdate,
    *,
    block_reserved_shipment: bool = False,
) -> DocumentRead | None:
    """Update a document inside an existing `tenant_tx` and re-post if applicable."""
    current = await docs_repo.get_document_by_id(conn, tenant_id, document_id)
    if current is None:
        return None
    await enforce_closed_period(conn, tenant_id, current.doc_type, current.moment)
    if payload.moment is not None:
        await enforce_closed_period(conn, tenant_id, current.doc_type, payload.moment)

    target_applicable = (
        payload.applicable
        if "applicable" in payload.model_fields_set and payload.applicable is not None
        else current.applicable
    )

    if current.applicable:
        await unpost_document_in_tx(conn, tenant_id, current)

    updated = await docs_repo.update_document_fields(conn, tenant_id, document_id, payload)
    if updated is None:
        return None

    if target_applicable:
        await post_document_in_tx(
            conn,
            tenant_id,
            updated,
            block_reserved_shipment=block_reserved_shipment,
        )

    return await docs_repo.get_document_by_id(conn, tenant_id, document_id)


async def update_document(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    document_id: UUID,
    payload: DocumentUpdate,
    *,
    block_reserved_shipment: bool = False,
) -> DocumentRead | None:
    """Update a document honoring `model_fields_set` and re-posting if applicable."""
    async with tenant_tx(pool, tenant_id) as conn:
        return await update_document_in_tx(
            conn,
            tenant_id,
            document_id,
            payload,
            block_reserved_shipment=block_reserved_shipment,
        )


async def delete_document_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
) -> bool:
    """Unpost (if applicable) and soft-delete a document inside an existing `tenant_tx`."""
    current = await docs_repo.get_document_by_id(conn, tenant_id, document_id)
    if current is None:
        return False
    await enforce_closed_period(conn, tenant_id, current.doc_type, current.moment)
    if current.applicable:
        await unpost_document_in_tx(conn, tenant_id, current)
    return await docs_repo.soft_delete_document(conn, tenant_id, document_id)


async def delete_document(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    document_id: UUID,
) -> bool:
    """Unpost (if applicable) and soft-delete a document."""
    async with tenant_tx(pool, tenant_id) as conn:
        return await delete_document_in_tx(conn, tenant_id, document_id)


async def _get_tenant_settings(
    conn: AsyncConnection,
    tenant_id: UUID,
) -> tuple[CostingMethod, StockPolicy]:
    cur = await conn.execute(
        "SELECT costing_method, stock_policy FROM tenants WHERE id = %s",
        (tenant_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise BormoSkladError(f"Tenant {tenant_id} not found", code=1001)
    method: CostingMethod = row[0]
    policy: StockPolicy = row[1]
    return method, policy


async def _expand_lines_for_posting(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
) -> list[tuple[DocumentLineRead, UUID, Qty, str, MinorMoney | None]]:
    """Return `(source_line, assortment_id, qty, tracking_type, bundle_overhead_per_unit)`."""
    if not doc.positions:
        return []

    item_ids = list({line.assortment_id for line in doc.positions})
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, kind, tracking_type, weight_grams, volume_ml, bundle_overhead_minor
            FROM assortment
            WHERE tenant_id = %s AND id = ANY(%s)
            """,
            (tenant_id, item_ids),
        )
        meta_by_id = {r["id"]: r for r in await cur.fetchall()}

    expanded: list[tuple[DocumentLineRead, UUID, Qty, str, MinorMoney | None]] = []
    is_outward_or_move = doc.doc_type in OUTWARD_DOC_TYPES or doc.doc_type == "move"

    for line in doc.positions:
        meta = meta_by_id.get(line.assortment_id)
        if meta is None:
            raise BormoSkladError(f"Assortment {line.assortment_id} not found", code=3012)
        kind: str = meta["kind"]
        if kind == "service":
            continue
        if kind == "bundle" and is_outward_or_move:
            comps = await catalog_repo.get_bundle_components(conn, tenant_id, line.assortment_id)
            if not comps:
                raise BormoSkladError(f"Bundle {line.assortment_id} has no components", code=3014)
            bundle_ovh = MinorMoney(int(meta.get("bundle_overhead_minor") or 0))
            comp_ids = [c.component_id for c in comps]
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    """
                    SELECT id, tracking_type FROM assortment
                    WHERE tenant_id = %s AND id = ANY(%s)
                    """,
                    (tenant_id, comp_ids),
                )
                comp_tracking = {r["id"]: r["tracking_type"] for r in await cur.fetchall()}
            for idx, comp in enumerate(comps):
                comp_qty = Qty(line.quantity * comp.quantity)
                expanded.append(
                    (
                        line,
                        comp.component_id,
                        comp_qty,
                        comp_tracking.get(comp.component_id, "NONE"),
                        bundle_ovh if idx == 0 and bundle_ovh > 0 else None,
                    )
                )
            continue

        expanded.append(
            (line, line.assortment_id, Qty(line.quantity), str(meta["tracking_type"]), None)
        )

    return expanded


async def post_document_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
    *,
    block_reserved_shipment: bool = False,
) -> None:
    """Post a document inside an active `tenant_tx`."""
    t0 = time.monotonic_ns()
    if doc.doc_type in ("processing", "inventory"):
        raise BormoSkladError(
            f"Document type '{doc.doc_type}' must be posted via its dedicated service",
            code=3025,
        )

    if doc.doc_type == "customerorder":
        await _post_customerorder(conn, tenant_id, doc)
        await docs_repo.set_document_applicable(conn, tenant_id, doc.id, applicable=True)
        await run_matching_scenarios(
            conn,
            tenant_id=tenant_id,
            doc_type=doc.doc_type,
            event="POST",
            context={"doc_id": doc.id, "doc_type": doc.doc_type, "sum_minor": doc.sum_minor},
        )
        metrics_registry.observe_doc_posting_ms(max(1, (time.monotonic_ns() - t0) // 1_000_000))
        return

    if doc.doc_type == "purchaseorder":
        await _post_purchaseorder(conn, tenant_id, doc)
        await docs_repo.set_document_applicable(conn, tenant_id, doc.id, applicable=True)
        await run_matching_scenarios(
            conn,
            tenant_id=tenant_id,
            doc_type=doc.doc_type,
            event="POST",
            context={"doc_id": doc.id, "doc_type": doc.doc_type, "sum_minor": doc.sum_minor},
        )
        metrics_registry.observe_doc_posting_ms(max(1, (time.monotonic_ns() - t0) // 1_000_000))
        return

    if doc.warehouse_id is None:
        raise BormoSkladError(f"Document {doc.doc_type} requires warehouse_id", code=3020)
    if doc.doc_type == "move" and doc.target_wh_id is None:
        raise BormoSkladError("Move document requires target_wh_id", code=3021)

    costing_method, stock_policy = await _get_tenant_settings(conn, tenant_id)

    # Allocate overhead across document lines via Rust Largest Remainder (batched UNNEST).
    allocated_overheads = await _allocate_doc_overhead(conn, tenant_id, doc)
    if doc.positions and any(ovh != 0 for ovh in allocated_overheads):
        await conn.execute(
            """
            UPDATE document_lines AS dl
            SET allocated_overhead_minor = v.ovh
            FROM unnest(%s::uuid[], %s::bigint[]) AS v(line_id, ovh)
            WHERE dl.tenant_id = %s AND dl.id = v.line_id
            """,
            ([ln.id for ln in doc.positions], allocated_overheads, tenant_id),
        )

    overhead_by_line = {
        line.id: ovh for line, ovh in zip(doc.positions, allocated_overheads, strict=True)
    }
    expanded = await _expand_lines_for_posting(conn, tenant_id, doc)
    if not expanded:
        await docs_repo.set_document_applicable(conn, tenant_id, doc.id, applicable=True)
        return

    keys: list[tuple[UUID, UUID]] = []
    for _, item_id, _, _, _ in expanded:
        keys.append((doc.warehouse_id, item_id))
        if doc.doc_type == "move" and doc.target_wh_id is not None:
            keys.append((doc.target_wh_id, item_id))

    locked = await lock_stock_balances(conn, tenant_id, keys)

    # Release linked reserves (demand -> customerorder) or intransit (supply -> purchaseorder).
    if doc.doc_type in ("demand", "retaildemand"):
        await _release_linked_reserves(conn, tenant_id, doc, locked)
        if block_reserved_shipment:
            for _, item_id, qty, _, _ in expanded:
                bal = locked[(doc.warehouse_id, item_id)]
                unreserved = bal.stock_qty - bal.reserve_qty
                if unreserved < qty:
                    raise InsufficientStockError(
                        f"Reserved stock blocks shipment of {item_id}: "
                        f"unreserved={unreserved}, requested={qty}"
                    )
    elif doc.doc_type == "supply":
        await _release_linked_intransit(conn, tenant_id, doc, locked)

    if doc.doc_type == "move":
        assert doc.target_wh_id is not None
        await _post_move_document(
            conn,
            tenant_id,
            doc,
            doc.warehouse_id,
            doc.target_wh_id,
            expanded,
            overhead_by_line,
            locked,
            costing_method,
            stock_policy,
        )
    else:
        direction: int = 1 if doc.doc_type in INWARD_DOC_TYPES else -1
        await _post_single_warehouse_moves(
            conn,
            tenant_id,
            doc,
            doc.warehouse_id,
            direction,
            expanded,
            overhead_by_line,
            locked,
            costing_method,
            stock_policy,
        )

    await docs_repo.set_document_applicable(conn, tenant_id, doc.id, applicable=True)
    affected_items = list({item_id for _, item_id, _, _, _ in expanded})
    await bump_sync_state_in_tx(conn, tenant_id, doc.warehouse_id, affected_items)
    if doc.doc_type == "move" and doc.target_wh_id is not None:
        await bump_sync_state_in_tx(conn, tenant_id, doc.target_wh_id, affected_items)
    await run_matching_scenarios(
        conn,
        tenant_id=tenant_id,
        doc_type=doc.doc_type,
        event="POST",
        context={"doc_id": doc.id, "doc_type": doc.doc_type, "sum_minor": doc.sum_minor},
    )
    metrics_registry.observe_doc_posting_ms(max(1, (time.monotonic_ns() - t0) // 1_000_000))


async def _allocate_doc_overhead(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
) -> list[int]:
    if not doc.positions or doc.overhead_minor == 0:
        return [0] * len(doc.positions)

    if doc.overhead_dist == "price":
        weights = [
            max(0, (qty_to_scaled_int(line.quantity) * line.price_minor) // QTY_SCALE)
            for line in doc.positions
        ]
    else:
        item_ids = [line.assortment_id for line in doc.positions]
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, weight_grams, volume_ml FROM assortment
                WHERE tenant_id = %s AND id = ANY(%s)
                """,
                (tenant_id, item_ids),
            )
            dims = {r["id"]: r for r in await cur.fetchall()}
        col = "weight_grams" if doc.overhead_dist == "weight" else "volume_ml"
        weights = [
            max(
                0,
                (qty_to_scaled_int(line.quantity) * int(dims[line.assortment_id][col]))
                // QTY_SCALE,
            )
            for line in doc.positions
        ]

    return allocate_overhead(doc.overhead_minor, weights)


async def _post_single_warehouse_moves(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
    warehouse_id: UUID,
    direction: int,
    expanded: list[tuple[DocumentLineRead, UUID, Qty, str, MinorMoney | None]],
    overhead_by_line: dict[UUID, int],
    locked: dict[tuple[UUID, UUID], StockBalanceRead],
    costing_method: CostingMethod,
    stock_policy: StockPolicy,
) -> None:
    ledger_inputs: list[LedgerEntryCreate] = []
    cost_moves: list[PostingMoveInput] = []
    # Map unique synthetic move line id -> original document_line.id
    orig_line_by_move_id: dict[UUID, UUID] = {}
    bundle_ovh_by_orig_line: dict[UUID, int] = {}

    lot_ids = list({line.lot_id for line, _, _, _, _ in expanded if line.lot_id is not None})
    expiry_by_lot: dict[UUID, date | None] = {}
    if lot_ids:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT id, expiry_date FROM assortment WHERE tenant_id = %s AND id = ANY(%s)",
                (tenant_id, lot_ids),
            )
            expiry_by_lot = {r["id"]: r["expiry_date"] for r in await cur.fetchall()}

    parent_unit_costs: dict[UUID, MinorMoney] = {}
    is_return_doc = doc.doc_type in ("salesreturn", "retailsalesreturn")
    if is_return_doc and direction == 1:
        links = await docs_repo.get_parent_links(conn, tenant_id, doc.id)
        for link in links:
            parent_doc = await docs_repo.get_document_by_id(conn, tenant_id, link.parent_doc_id)
            if parent_doc is not None and parent_doc.doc_type in ("demand", "retaildemand"):
                for p_line in parent_doc.positions:
                    p_qty_scaled = qty_to_scaled_int(p_line.quantity)
                    if p_qty_scaled > 0 and p_line.assortment_id not in parent_unit_costs:
                        parent_unit_costs[p_line.assortment_id] = MinorMoney(
                            (p_line.computed_cost_minor * QTY_SCALE) // p_qty_scaled
                        )

    currency_rate = (
        doc.currency_rate if doc.currency_rate and doc.currency_rate > 0 else Decimal("1")
    )

    for line, item_id, qty, tracking_type, bundle_ovh in expanded:
        if bundle_ovh is not None and bundle_ovh > 0:
            bundle_ovh_by_orig_line[line.id] = int(calc_line_cost_minor(line.quantity, bundle_ovh))
        await validate_tracking_codes(
            conn,
            tenant_id=tenant_id,
            assortment_id=item_id,
            tracking_type=tracking_type,
            direction=direction,
            qty=qty,
            tracking_codes=line.tracking_codes,
            warehouse_id=warehouse_id,
        )
        if line.lot_id is not None or line.slot_id is not None:
            await upsert_lot_slot_balance(
                conn,
                tenant_id=tenant_id,
                warehouse_id=warehouse_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                slot_id=line.slot_id,
                qty_delta=qty if direction == 1 else -qty,
            )
        move_line_id = uuid7() if item_id != line.assortment_id else line.id
        orig_line_by_move_id[move_line_id] = line.id

        unit_cost: MinorMoney | None = None
        if direction == 1:
            if is_return_doc:
                unit_cost = parent_unit_costs.get(item_id)
            else:
                qty_scaled = qty_to_scaled_int(qty)
                ovh = overhead_by_line.get(line.id, 0)
                ovh_per_unit = (ovh * QTY_SCALE) // qty_scaled if qty_scaled > 0 else 0
                unit_price_net_dec = (
                    Decimal(line.price_minor)
                    * Decimal(10_000 - line.discount_bps)
                    / Decimal(10_000)
                ) * currency_rate
                unit_price_net = int(
                    unit_price_net_dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                )
                unit_cost = MinorMoney(unit_price_net + ovh_per_unit)

        lot_expiry = expiry_by_lot.get(line.lot_id) if line.lot_id is not None else None

        ledger_inputs.append(
            LedgerEntryCreate(
                tenant_id=tenant_id,
                warehouse_id=warehouse_id,
                slot_id=line.slot_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                document_id=doc.id,
                doc_line_id=move_line_id,
                doc_revision=doc.revision,
                doc_type=doc.doc_type,
                moment=doc.moment,
                direction=1 if direction == 1 else -1,
                qty_delta=qty,
                inward_unit_cost_minor=unit_cost,
                orig_doc_line_id=line.id,
            )
        )
        cost_moves.append(
            PostingMoveInput(
                warehouse_id=warehouse_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                slot_id=line.slot_id,
                expiry_date=lot_expiry,
                doc_line_id=move_line_id,
                direction=1 if direction == 1 else -1,
                qty=qty,
                inward_unit_cost_minor=unit_cost,
                tracking_type=tracking_type,  # type: ignore[arg-type]
                is_sales_return=is_return_doc,
            )
        )

    appended = await append_ledger_entries(conn, ledger_inputs)
    seq_by_line = {e.doc_line_id: e.seq_id for e in appended}
    snaps = {
        k: CostBalanceSnapshot(
            warehouse_id=v.warehouse_id,
            assortment_id=v.assortment_id,
            stock_qty=v.stock_qty,
            total_cost_minor=v.total_cost_minor,
            last_moment=v.last_moment,
            recalc_from=v.recalc_from,
        )
        for k, v in locked.items()
    }
    cost_out = await post_costing_moves(
        conn,
        tenant_id=tenant_id,
        moment=doc.moment,
        costing_method=costing_method,
        stock_policy=stock_policy,
        moves=cost_moves,
        balances=snaps,
        ledger_seq_by_line=seq_by_line,
    )

    # Batch-update stock_ledger.computed_cost_minor & document_lines.computed_cost_minor via UNNEST
    cost_by_orig_line: dict[UUID, int] = {}
    neg_by_orig_line: dict[UUID, bool] = {}
    ledger_seqs_upd: list[int] = []
    ledger_costs_upd: list[int] = []
    for res in cost_out.line_results:
        ledger_seqs_upd.append(seq_by_line[res.doc_line_id])
        ledger_costs_upd.append(res.computed_cost_minor)
        orig_id = orig_line_by_move_id[res.doc_line_id]
        cost_by_orig_line[orig_id] = cost_by_orig_line.get(orig_id, 0) + res.computed_cost_minor
        neg_by_orig_line[orig_id] = neg_by_orig_line.get(orig_id, False) or res.has_negative_cost

    if ledger_seqs_upd:
        await conn.execute(
            """
            UPDATE stock_ledger AS sl
            SET computed_cost_minor = v.cost_minor
            FROM unnest(%s::bigint[], %s::bigint[]) AS v(seq_id, cost_minor)
            WHERE sl.tenant_id = %s AND sl.seq_id = v.seq_id
            """,
            (ledger_seqs_upd, ledger_costs_upd, tenant_id),
        )

    if cost_by_orig_line:
        orig_ids_upd = list(cost_by_orig_line.keys())
        orig_costs_upd = [
            cost_by_orig_line[oid] + bundle_ovh_by_orig_line.get(oid, 0) for oid in orig_ids_upd
        ]
        orig_negs_upd = [neg_by_orig_line[oid] for oid in orig_ids_upd]
        await conn.execute(
            """
            UPDATE document_lines AS dl
            SET computed_cost_minor = v.cost_minor, has_negative_cost = v.has_neg
            FROM unnest(%s::uuid[], %s::bigint[], %s::boolean[]) AS v(line_id, cost_minor, has_neg)
            WHERE dl.tenant_id = %s AND dl.id = v.line_id
            """,
            (orig_ids_upd, orig_costs_upd, orig_negs_upd, tenant_id),
        )

    await update_stock_balances_batch(
        conn,
        tenant_id,
        [
            StockBalanceUpdate(
                warehouse_id=b.warehouse_id,
                assortment_id=b.assortment_id,
                stock_qty=b.stock_qty,
                total_cost_minor=b.total_cost_minor,
                last_moment=b.last_moment,
                recalc_from=b.recalc_from,
            )
            for b in cost_out.updated_balances
        ],
    )


async def _post_move_document(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
    source_wh_id: UUID,
    target_wh_id: UUID,
    expanded: list[tuple[DocumentLineRead, UUID, Qty, str, MinorMoney | None]],
    overhead_by_line: dict[UUID, int],
    locked: dict[tuple[UUID, UUID], StockBalanceRead],
    costing_method: CostingMethod,
    stock_policy: StockPolicy,
) -> None:
    """Paired transfer: outward from `source_wh_id`, inward to `target_wh_id` at actual cost."""
    out_ledger_inputs: list[LedgerEntryCreate] = []
    out_cost_moves: list[PostingMoveInput] = []
    orig_line_by_move_id: dict[UUID, UUID] = {}

    lot_ids = list({line.lot_id for line, _, _, _, _ in expanded if line.lot_id is not None})
    expiry_by_lot: dict[UUID, date | None] = {}
    if lot_ids:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT id, expiry_date FROM assortment WHERE tenant_id = %s AND id = ANY(%s)",
                (tenant_id, lot_ids),
            )
            expiry_by_lot = {r["id"]: r["expiry_date"] for r in await cur.fetchall()}

    for line, item_id, qty, tracking_type, _ in expanded:
        await validate_tracking_codes(
            conn,
            tenant_id=tenant_id,
            assortment_id=item_id,
            tracking_type=tracking_type,
            direction=-1,
            qty=qty,
            tracking_codes=line.tracking_codes,
            warehouse_id=source_wh_id,
        )
        if line.lot_id is not None or line.slot_id is not None:
            await upsert_lot_slot_balance(
                conn,
                tenant_id=tenant_id,
                warehouse_id=source_wh_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                slot_id=line.slot_id,
                qty_delta=-qty,
            )
        move_id = line.id if item_id == line.assortment_id else uuid7()
        orig_line_by_move_id[move_id] = line.id
        out_ledger_inputs.append(
            LedgerEntryCreate(
                tenant_id=tenant_id,
                warehouse_id=source_wh_id,
                slot_id=line.slot_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                document_id=doc.id,
                doc_line_id=move_id,
                doc_revision=doc.revision,
                doc_type="move",
                moment=doc.moment,
                direction=-1,
                qty_delta=qty,
                orig_doc_line_id=line.id,
            )
        )
        out_cost_moves.append(
            PostingMoveInput(
                warehouse_id=source_wh_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                slot_id=line.slot_id,
                expiry_date=expiry_by_lot.get(line.lot_id) if line.lot_id is not None else None,
                doc_line_id=move_id,
                direction=-1,
                qty=qty,
                tracking_type=tracking_type,  # type: ignore[arg-type]
            )
        )

    out_appended = await append_ledger_entries(conn, out_ledger_inputs)
    out_seq_by_line = {e.doc_line_id: e.seq_id for e in out_appended}
    snaps = {
        k: CostBalanceSnapshot(
            warehouse_id=v.warehouse_id,
            assortment_id=v.assortment_id,
            stock_qty=v.stock_qty,
            total_cost_minor=v.total_cost_minor,
            last_moment=v.last_moment,
            recalc_from=v.recalc_from,
        )
        for k, v in locked.items()
    }
    out_res = await post_costing_moves(
        conn,
        tenant_id=tenant_id,
        moment=doc.moment,
        costing_method=costing_method,
        stock_policy=stock_policy,
        moves=out_cost_moves,
        balances=snaps,
        ledger_seq_by_line=out_seq_by_line,
    )

    out_cost_by_move_id: dict[UUID, int] = {}
    neg_by_orig_line: dict[UUID, bool] = {}
    out_seqs_upd: list[int] = []
    out_costs_upd: list[int] = []
    for r in out_res.line_results:
        out_cost_by_move_id[r.doc_line_id] = r.computed_cost_minor
        orig_id = orig_line_by_move_id[r.doc_line_id]
        neg_by_orig_line[orig_id] = neg_by_orig_line.get(orig_id, False) or r.has_negative_cost
        out_seqs_upd.append(out_seq_by_line[r.doc_line_id])
        out_costs_upd.append(r.computed_cost_minor)
    if out_seqs_upd:
        await conn.execute(
            """
            UPDATE stock_ledger AS sl
            SET computed_cost_minor = v.cost_minor
            FROM unnest(%s::bigint[], %s::bigint[]) AS v(seq_id, cost_minor)
            WHERE sl.tenant_id = %s AND sl.seq_id = v.seq_id
            """,
            (out_seqs_upd, out_costs_upd, tenant_id),
        )
    for b in out_res.updated_balances:
        snaps[(b.warehouse_id, b.assortment_id)] = b

    in_ledger_inputs: list[LedgerEntryCreate] = []
    in_cost_moves: list[PostingMoveInput] = []
    in_orig_line_by_move_id: dict[UUID, UUID] = {}
    for (line, item_id, qty, tracking_type, _), out_move in zip(
        expanded, out_cost_moves, strict=True
    ):
        await validate_tracking_codes(
            conn,
            tenant_id=tenant_id,
            assortment_id=item_id,
            tracking_type=tracking_type,
            direction=1,
            qty=qty,
            tracking_codes=line.tracking_codes,
            warehouse_id=target_wh_id,
        )
        if line.lot_id is not None or line.slot_id is not None:
            await upsert_lot_slot_balance(
                conn,
                tenant_id=tenant_id,
                warehouse_id=target_wh_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                slot_id=line.slot_id,
                qty_delta=qty,
            )
        actual_cost = out_cost_by_move_id[out_move.doc_line_id]
        ovh = overhead_by_line.get(line.id, 0)
        qty_scaled = qty_to_scaled_int(qty)
        unit_cost = MinorMoney(
            ((actual_cost + ovh) * QTY_SCALE) // qty_scaled if qty_scaled > 0 else 0
        )
        in_move_id = uuid7()
        in_orig_line_by_move_id[in_move_id] = line.id
        in_ledger_inputs.append(
            LedgerEntryCreate(
                tenant_id=tenant_id,
                warehouse_id=target_wh_id,
                slot_id=line.slot_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                document_id=doc.id,
                doc_line_id=in_move_id,
                doc_revision=doc.revision,
                doc_type="move",
                moment=doc.moment,
                direction=1,
                qty_delta=qty,
                inward_unit_cost_minor=unit_cost,
                orig_doc_line_id=line.id,
                linked_ledger_seq=out_seq_by_line[out_move.doc_line_id],
            )
        )
        in_cost_moves.append(
            PostingMoveInput(
                warehouse_id=target_wh_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                slot_id=line.slot_id,
                expiry_date=expiry_by_lot.get(line.lot_id) if line.lot_id is not None else None,
                doc_line_id=in_move_id,
                direction=1,
                qty=qty,
                inward_unit_cost_minor=unit_cost,
                tracking_type=tracking_type,  # type: ignore[arg-type]
            )
        )

    in_appended = await append_ledger_entries(conn, in_ledger_inputs)
    in_seq_by_line = {e.doc_line_id: e.seq_id for e in in_appended}
    in_res = await post_costing_moves(
        conn,
        tenant_id=tenant_id,
        moment=doc.moment,
        costing_method=costing_method,
        stock_policy=stock_policy,
        moves=in_cost_moves,
        balances=snaps,
        ledger_seq_by_line=in_seq_by_line,
    )

    in_cost_by_orig_line: dict[UUID, int] = {}
    in_seqs_upd: list[int] = []
    in_costs_upd: list[int] = []
    for r in in_res.line_results:
        in_seqs_upd.append(in_seq_by_line[r.doc_line_id])
        in_costs_upd.append(r.computed_cost_minor)
        orig_id = in_orig_line_by_move_id[r.doc_line_id]
        in_cost_by_orig_line[orig_id] = in_cost_by_orig_line.get(orig_id, 0) + r.computed_cost_minor

    if in_seqs_upd:
        await conn.execute(
            """
            UPDATE stock_ledger AS sl
            SET computed_cost_minor = v.cost_minor
            FROM unnest(%s::bigint[], %s::bigint[]) AS v(seq_id, cost_minor)
            WHERE sl.tenant_id = %s AND sl.seq_id = v.seq_id
            """,
            (in_seqs_upd, in_costs_upd, tenant_id),
        )
    if in_cost_by_orig_line:
        in_orig_ids = list(in_cost_by_orig_line.keys())
        in_orig_costs = [in_cost_by_orig_line[oid] for oid in in_orig_ids]
        in_orig_negs = [neg_by_orig_line.get(oid, False) for oid in in_orig_ids]
        await conn.execute(
            """
            UPDATE document_lines AS dl
            SET computed_cost_minor = v.cost_minor, has_negative_cost = v.has_neg
            FROM unnest(%s::uuid[], %s::bigint[], %s::boolean[]) AS v(line_id, cost_minor, has_neg)
            WHERE dl.tenant_id = %s AND dl.id = v.line_id
            """,
            (in_orig_ids, in_orig_costs, in_orig_negs, tenant_id),
        )

    await update_stock_balances_batch(
        conn,
        tenant_id,
        [
            StockBalanceUpdate(
                warehouse_id=b.warehouse_id,
                assortment_id=b.assortment_id,
                stock_qty=b.stock_qty,
                total_cost_minor=b.total_cost_minor,
                last_moment=b.last_moment,
                recalc_from=b.recalc_from,
            )
            for b in in_res.updated_balances
        ],
    )


async def _post_customerorder(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
) -> None:
    if doc.warehouse_id is None or doc.reserve_mode == "NONE" or not doc.positions:
        return
    keys = [(doc.warehouse_id, line.assortment_id) for line in doc.positions]
    await lock_stock_balances(conn, tenant_id, keys)
    for line in doc.positions:
        res_qty = line.quantity if doc.reserve_mode == "ALL" else line.reserve_qty
        if res_qty > 0:
            await conn.execute(
                """
                UPDATE stock_balances
                SET reserve_qty = reserve_qty + %s
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                """,
                (res_qty, tenant_id, doc.warehouse_id, line.assortment_id),
            )
    await bump_sync_state_in_tx(
        conn, tenant_id, doc.warehouse_id, [line.assortment_id for line in doc.positions]
    )


async def _post_purchaseorder(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
) -> None:
    if doc.warehouse_id is None or not doc.positions:
        return
    keys = [(doc.warehouse_id, line.assortment_id) for line in doc.positions]
    await lock_stock_balances(conn, tenant_id, keys)
    for line in doc.positions:
        in_qty = line.intransit_qty if line.intransit_qty > 0 else line.quantity
        if in_qty > 0:
            await conn.execute(
                """
                UPDATE stock_balances
                SET intransit_qty = intransit_qty + %s
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                """,
                (in_qty, tenant_id, doc.warehouse_id, line.assortment_id),
            )
    await bump_sync_state_in_tx(
        conn, tenant_id, doc.warehouse_id, [line.assortment_id for line in doc.positions]
    )


async def _release_linked_reserves(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
    locked: dict[tuple[UUID, UUID], StockBalanceRead],
) -> None:
    links = await docs_repo.get_parent_links(conn, tenant_id, doc.id)
    if not links or doc.warehouse_id is None:
        return
    for link in links:
        parent = await docs_repo.get_document_by_id(conn, tenant_id, link.parent_doc_id)
        if (
            parent is None
            or parent.doc_type != "customerorder"
            or not parent.applicable
            or parent.reserve_mode == "NONE"
        ):
            continue
        order_reserved: dict[UUID, Decimal] = {}
        for pl in parent.positions:
            r_qty = pl.quantity if parent.reserve_mode == "ALL" else pl.reserve_qty
            if r_qty > 0:
                order_reserved[pl.assortment_id] = (
                    order_reserved.get(pl.assortment_id, Decimal("0")) + r_qty
                )
        for line in doc.positions:
            key = (doc.warehouse_id, line.assortment_id)
            bal = locked.get(key)
            avail_order_res = order_reserved.get(line.assortment_id, Decimal("0"))
            if bal is not None and bal.reserve_qty > 0 and avail_order_res > 0:
                release = min(bal.reserve_qty, line.quantity, avail_order_res)
                if release <= 0:
                    continue
                await conn.execute(
                    """
                    UPDATE stock_balances
                    SET reserve_qty = GREATEST(0, reserve_qty - %s)
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (release, tenant_id, doc.warehouse_id, line.assortment_id),
                )
                await conn.execute(
                    """
                    INSERT INTO document_commitment_releases (
                        tenant_id, document_id, order_doc_id, warehouse_id,
                        assortment_id, commitment_type, released_qty
                    ) VALUES (%s, %s, %s, %s, %s, 'RESERVE', %s)
                    ON CONFLICT (
                        tenant_id, document_id, order_doc_id,
                        warehouse_id, assortment_id, commitment_type
                    ) DO UPDATE SET
                        released_qty = (
                            document_commitment_releases.released_qty + EXCLUDED.released_qty
                        )
                    """,
                    (tenant_id, doc.id, parent.id, doc.warehouse_id, line.assortment_id, release),
                )
                bal.reserve_qty = bal.reserve_qty - release
                order_reserved[line.assortment_id] = avail_order_res - release


async def _release_linked_intransit(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
    locked: dict[tuple[UUID, UUID], StockBalanceRead],
) -> None:
    links = await docs_repo.get_parent_links(conn, tenant_id, doc.id)
    if not links or doc.warehouse_id is None:
        return
    for link in links:
        parent = await docs_repo.get_document_by_id(conn, tenant_id, link.parent_doc_id)
        if parent is None or parent.doc_type != "purchaseorder" or not parent.applicable:
            continue
        order_intransit: dict[UUID, Decimal] = {}
        for pl in parent.positions:
            i_qty = pl.intransit_qty if pl.intransit_qty > 0 else pl.quantity
            if i_qty > 0:
                order_intransit[pl.assortment_id] = (
                    order_intransit.get(pl.assortment_id, Decimal("0")) + i_qty
                )
        for line in doc.positions:
            key = (doc.warehouse_id, line.assortment_id)
            bal = locked.get(key)
            avail_order_in = order_intransit.get(line.assortment_id, Decimal("0"))
            if bal is not None and bal.intransit_qty > 0 and avail_order_in > 0:
                release = min(bal.intransit_qty, line.quantity, avail_order_in)
                if release <= 0:
                    continue
                await conn.execute(
                    """
                    UPDATE stock_balances
                    SET intransit_qty = GREATEST(0, intransit_qty - %s)
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (release, tenant_id, doc.warehouse_id, line.assortment_id),
                )
                await conn.execute(
                    """
                    INSERT INTO document_commitment_releases (
                        tenant_id, document_id, order_doc_id, warehouse_id,
                        assortment_id, commitment_type, released_qty
                    ) VALUES (%s, %s, %s, %s, %s, 'INTRANSIT', %s)
                    ON CONFLICT (
                        tenant_id, document_id, order_doc_id,
                        warehouse_id, assortment_id, commitment_type
                    ) DO UPDATE SET
                        released_qty = (
                            document_commitment_releases.released_qty + EXCLUDED.released_qty
                        )
                    """,
                    (tenant_id, doc.id, parent.id, doc.warehouse_id, line.assortment_id, release),
                )
                bal.intransit_qty = bal.intransit_qty - release
                order_intransit[line.assortment_id] = avail_order_in - release


async def unpost_document_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
) -> None:
    """Unpost a document: deactivate ledger revision, reverse commitments, enqueue replay."""
    if doc.doc_type == "customerorder":
        if doc.warehouse_id is not None and doc.reserve_mode != "NONE":
            keys = [(doc.warehouse_id, line.assortment_id) for line in doc.positions]
            await lock_stock_balances(conn, tenant_id, keys)
            for line in doc.positions:
                res_qty = line.quantity if doc.reserve_mode == "ALL" else line.reserve_qty
                if res_qty > 0:
                    await conn.execute(
                        """
                        UPDATE stock_balances
                        SET reserve_qty = GREATEST(0, reserve_qty - %s)
                        WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                        """,
                        (res_qty, tenant_id, doc.warehouse_id, line.assortment_id),
                    )
        await docs_repo.set_document_applicable(
            conn, tenant_id, doc.id, applicable=False, bump_revision=True
        )
        if doc.warehouse_id is not None and doc.positions:
            await bump_sync_state_in_tx(
                conn, tenant_id, doc.warehouse_id, [line.assortment_id for line in doc.positions]
            )
        return

    if doc.doc_type == "purchaseorder":
        if doc.warehouse_id is not None:
            keys = [(doc.warehouse_id, line.assortment_id) for line in doc.positions]
            await lock_stock_balances(conn, tenant_id, keys)
            for line in doc.positions:
                in_qty = line.intransit_qty if line.intransit_qty > 0 else line.quantity
                if in_qty > 0:
                    await conn.execute(
                        """
                        UPDATE stock_balances
                        SET intransit_qty = GREATEST(0, intransit_qty - %s)
                        WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                        """,
                        (in_qty, tenant_id, doc.warehouse_id, line.assortment_id),
                    )
        await docs_repo.set_document_applicable(
            conn, tenant_id, doc.id, applicable=False, bump_revision=True
        )
        if doc.warehouse_id is not None and doc.positions:
            await bump_sync_state_in_tx(
                conn, tenant_id, doc.warehouse_id, [line.assortment_id for line in doc.positions]
            )
        return

    # Stock-moving document: fetch active ledger rows for this revision before deactivating.
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT warehouse_id, assortment_id, direction, qty_delta, lot_id, slot_id
            FROM stock_ledger
            WHERE tenant_id = %s AND document_id = %s AND doc_revision = %s AND is_active = TRUE
            """,
            (tenant_id, doc.id, doc.revision),
        )
        ledger_rows = await cur.fetchall()

    if ledger_rows:
        keys = [(r["warehouse_id"], r["assortment_id"]) for r in ledger_rows]
        await lock_stock_balances(conn, tenant_id, keys)
        await deactivate_document_ledger_revision(conn, tenant_id, doc.id, doc.revision)

        sync_by_wh: dict[UUID, list[UUID]] = {}
        for r in ledger_rows:
            wh_id = r["warehouse_id"]
            item_id = r["assortment_id"]
            delta = Decimal(r["qty_delta"]) * int(r["direction"])
            if r["lot_id"] is not None or r["slot_id"] is not None:
                await upsert_lot_slot_balance(
                    conn,
                    tenant_id=tenant_id,
                    warehouse_id=wh_id,
                    assortment_id=item_id,
                    lot_id=r["lot_id"],
                    slot_id=r["slot_id"],
                    qty_delta=-delta,
                )
            await conn.execute(
                """
                UPDATE stock_balances
                SET
                    stock_qty = stock_qty - %s,
                    recalc_from = COALESCE(LEAST(recalc_from, %s), %s)
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                """,
                (delta, doc.moment, doc.moment, tenant_id, wh_id, item_id),
            )
            await mark_checkpoints_dirty_from(conn, tenant_id, wh_id, item_id, doc.moment)
            sync_by_wh.setdefault(wh_id, []).append(item_id)
            lock_key = f"repost:{tenant_id}:{wh_id}:{item_id}"
            await enqueue_task(
                conn,
                queue_name="costing",
                task_name="costing.repost_sku",
                args={
                    "tenant_id": str(tenant_id),
                    "warehouse_id": str(wh_id),
                    "assortment_id": str(item_id),
                },
                lock=lock_key,
                queueing_lock=lock_key,
            )
        for wh_id, item_ids in sync_by_wh.items():
            await bump_sync_state_in_tx(conn, tenant_id, wh_id, item_ids)

    # Restore any reserves/intransit released when this document was posted.
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT r.warehouse_id, r.assortment_id, r.commitment_type, r.released_qty
            FROM document_commitment_releases AS r
            JOIN documents AS ord
              ON ord.tenant_id = r.tenant_id AND ord.id = r.order_doc_id
            WHERE r.tenant_id = %s
              AND r.document_id = %s
              AND ord.applicable = TRUE
              AND ord.deleted_at IS NULL
            """,
            (tenant_id, doc.id),
        )
        releases = await cur.fetchall()
    if releases:
        await lock_stock_balances(
            conn, tenant_id, [(r["warehouse_id"], r["assortment_id"]) for r in releases]
        )
        for rel in releases:
            col = "reserve_qty" if rel["commitment_type"] == "RESERVE" else "intransit_qty"
            await conn.execute(
                f"""
                UPDATE stock_balances
                SET {col} = {col} + %s
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                """,  # noqa: S608
                (rel["released_qty"], tenant_id, rel["warehouse_id"], rel["assortment_id"]),
            )
    await conn.execute(
        "DELETE FROM document_commitment_releases WHERE tenant_id = %s AND document_id = %s",
        (tenant_id, doc.id),
    )

    await docs_repo.set_document_applicable(
        conn, tenant_id, doc.id, applicable=False, bump_revision=True
    )
    await run_matching_scenarios(
        conn,
        tenant_id=tenant_id,
        doc_type=doc.doc_type,
        event="UNPOST",
        context={"doc_id": doc.id, "doc_type": doc.doc_type, "sum_minor": doc.sum_minor},
    )


async def execute_production_task(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    task_id: UUID,
    *,
    mode: str = "weighted",
) -> ProductionTaskRead:
    """Execute a production task atomically: consume materials, allocate cost, produce outputs."""
    async with tenant_tx(pool, tenant_id) as conn:
        bundle = await get_production_task_bundle_in_tx(conn, tenant_id, task_id)
        if bundle is None:
            raise BormoSkladError(f"Production task {task_id} not found", code=3060)
        task, plan, labor_sum = bundle
        if task.status == "DONE":
            return task

        mat_lines: list[DocumentLineCreate] = []
        for mat in plan.materials_json:
            qty = Qty(Decimal(str(mat["quantity"])) * task.volume)
            mat_lines.append(
                DocumentLineCreate(
                    assortment_id=UUID(str(mat["assortment_id"])),
                    quantity=qty,
                    price_minor=MinorMoney(0),
                )
            )

        total_input_cost = MinorMoney(0)
        if mat_lines:
            loss_doc = await create_document_in_tx(
                conn,
                tenant_id,
                DocumentCreate(
                    doc_type="loss",
                    doc_number=f"MRP-OUT-{str(task.id)[:8]}",
                    applicable=True,
                    organization_id=task.organization_id,
                    warehouse_id=task.warehouse_id,
                    positions=mat_lines,
                ),
            )
            total_input_cost = MinorMoney(
                sum(int(ln.computed_cost_minor) for ln in loss_doc.positions)
            )

        total_overhead = MinorMoney(int(plan.processing_overhead_minor) + int(labor_sum))
        output_qtys: list[Decimal] = [
            Decimal(str(p["quantity"])) * task.volume for p in plan.products_json
        ]
        weight_coeffs = [int(p.get("cost_weight", 100)) for p in plan.products_json]
        alloc_mode = "remap_equal" if mode == "remap_equal" else "weighted"
        allocated = allocate_processing_output_costs(
            total_input_cost,
            total_overhead,
            output_qtys,
            weight_coeffs,
            mode=alloc_mode,
        )

        out_lines: list[DocumentLineCreate] = []
        for prod, out_qty, alloc_cost in zip(
            plan.products_json, output_qtys, allocated, strict=True
        ):
            qty_scaled = qty_to_scaled_int(out_qty)
            unit_price = (
                MinorMoney((int(alloc_cost) * QTY_SCALE + (qty_scaled // 2)) // qty_scaled)
                if qty_scaled > 0
                else MinorMoney(0)
            )
            out_lines.append(
                DocumentLineCreate(
                    assortment_id=UUID(str(prod["assortment_id"])),
                    quantity=Qty(out_qty),
                    price_minor=unit_price,
                )
            )

        if out_lines:
            await create_document_in_tx(
                conn,
                tenant_id,
                DocumentCreate(
                    doc_type="enter",
                    doc_number=f"MRP-IN-{str(task.id)[:8]}",
                    applicable=True,
                    organization_id=task.organization_id,
                    warehouse_id=task.target_wh_id,
                    positions=out_lines,
                ),
            )

        return await mark_production_task_done_in_tx(conn, tenant_id, task_id)
