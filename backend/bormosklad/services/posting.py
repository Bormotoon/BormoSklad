"""Document posting, unposting, bundle expansion, overhead allocation, and 3-plane reserves."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from psycopg.rows import dict_row

from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError, InsufficientStockError
from bormosklad.core.money import QTY_SCALE, MinorMoney, Qty, qty_to_scaled_int
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog import repository as catalog_repo
from bormosklad.modules.costing.schemas import (
    CostBalanceSnapshot,
    CostingMethod,
    PostingMoveInput,
    StockPolicy,
)
from bormosklad.modules.costing.service import post_costing_moves
from bormosklad.modules.docs import repository as docs_repo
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
from bormosklad.modules.inventory.schemas import LedgerEntryCreate, StockBalanceUpdate

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from bormosklad.modules.docs.schemas import (
        DocumentCreate,
        DocumentLineRead,
        DocumentRead,
        DocumentUpdate,
    )
    from bormosklad.modules.inventory.schemas import StockBalanceRead

INWARD_DOC_TYPES = frozenset({"supply", "enter", "salesreturn", "retailsalesreturn"})
OUTWARD_DOC_TYPES = frozenset({"demand", "loss", "purchasereturn", "retaildemand"})


async def create_document(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: DocumentCreate,
    *,
    block_reserved_shipment: bool = False,
) -> DocumentRead:
    """Create a document (idempotent by sync_id) and post it if `applicable=True`."""
    async with tenant_tx(pool, tenant_id) as conn:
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
        current = await docs_repo.get_document_by_id(conn, tenant_id, document_id)
        if current is None:
            return None
        await enforce_closed_period(
            conn, tenant_id, current.doc_type, payload.moment or current.moment
        )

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


async def delete_document_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
) -> bool:
    """Unpost (if applicable) and soft-delete a document inside an existing `tenant_tx`."""
    current = await docs_repo.get_document_by_id(conn, tenant_id, document_id)
    if current is None:
        return False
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
            SELECT id, kind, tracking_type, weight_grams, volume_ml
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
            for comp in comps:
                comp_qty = Qty(line.quantity * comp.quantity)
                expanded.append(
                    (
                        line,
                        comp.component_id,
                        comp_qty,
                        comp_tracking.get(comp.component_id, "NONE"),
                        None,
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
    if doc.doc_type == "customerorder":
        await _post_customerorder(conn, tenant_id, doc)
        await docs_repo.set_document_applicable(conn, tenant_id, doc.id, applicable=True)
        return

    if doc.doc_type == "purchaseorder":
        await _post_purchaseorder(conn, tenant_id, doc)
        await docs_repo.set_document_applicable(conn, tenant_id, doc.id, applicable=True)
        return

    if doc.warehouse_id is None:
        raise BormoSkladError(f"Document {doc.doc_type} requires warehouse_id", code=3020)
    if doc.doc_type == "move" and doc.target_wh_id is None:
        raise BormoSkladError("Move document requires target_wh_id", code=3021)

    costing_method, stock_policy = await _get_tenant_settings(conn, tenant_id)

    # Allocate overhead across document lines via Rust Largest Remainder.
    allocated_overheads = await _allocate_doc_overhead(conn, tenant_id, doc)
    for line, ovh in zip(doc.positions, allocated_overheads, strict=True):
        await conn.execute(
            """
            UPDATE document_lines
            SET allocated_overhead_minor = %s
            WHERE tenant_id = %s AND id = %s
            """,
            (ovh, tenant_id, line.id),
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

    for line, item_id, qty, tracking_type, _ in expanded:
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
            qty_scaled = qty_to_scaled_int(qty)
            ovh = overhead_by_line.get(line.id, 0)
            ovh_per_unit = (ovh * QTY_SCALE) // qty_scaled if qty_scaled > 0 else 0
            unit_price_net = (line.price_minor * (10_000 - line.discount_bps)) // 10_000
            unit_cost = MinorMoney(unit_price_net + ovh_per_unit)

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
            )
        )
        cost_moves.append(
            PostingMoveInput(
                warehouse_id=warehouse_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                slot_id=line.slot_id,
                doc_line_id=move_line_id,
                direction=1 if direction == 1 else -1,
                qty=qty,
                inward_unit_cost_minor=unit_cost,
                tracking_type=tracking_type,  # type: ignore[arg-type]
                is_sales_return=(doc.doc_type in ("salesreturn", "retailsalesreturn")),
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

    # Update stock_ledger.computed_cost_minor & document_lines.computed_cost_minor
    cost_by_orig_line: dict[UUID, int] = {}
    neg_by_orig_line: dict[UUID, bool] = {}
    for res in cost_out.line_results:
        seq_id = seq_by_line[res.doc_line_id]
        await conn.execute(
            "UPDATE stock_ledger SET computed_cost_minor = %s WHERE tenant_id = %s AND seq_id = %s",
            (res.computed_cost_minor, tenant_id, seq_id),
        )
        orig_id = orig_line_by_move_id[res.doc_line_id]
        cost_by_orig_line[orig_id] = cost_by_orig_line.get(orig_id, 0) + res.computed_cost_minor
        neg_by_orig_line[orig_id] = neg_by_orig_line.get(orig_id, False) or res.has_negative_cost

    for orig_id, total_cost in cost_by_orig_line.items():
        await conn.execute(
            """
            UPDATE document_lines
            SET computed_cost_minor = %s, has_negative_cost = %s
            WHERE tenant_id = %s AND id = %s
            """,
            (total_cost, neg_by_orig_line[orig_id], tenant_id, orig_id),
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
    locked: dict[tuple[UUID, UUID], StockBalanceRead],
    costing_method: CostingMethod,
    stock_policy: StockPolicy,
) -> None:
    """Paired transfer: outward from `source_wh_id`, inward to `target_wh_id` at actual cost."""
    out_ledger_inputs: list[LedgerEntryCreate] = []
    out_cost_moves: list[PostingMoveInput] = []
    qty_by_move_id: dict[UUID, Qty] = {}

    for line, item_id, qty, tracking_type, _ in expanded:
        move_id = line.id if item_id == line.assortment_id else uuid7()
        qty_by_move_id[move_id] = qty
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
            )
        )
        out_cost_moves.append(
            PostingMoveInput(
                warehouse_id=source_wh_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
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

    out_cost_by_move_id = {r.doc_line_id: r.computed_cost_minor for r in out_res.line_results}
    for b in out_res.updated_balances:
        snaps[(b.warehouse_id, b.assortment_id)] = b

    in_ledger_inputs: list[LedgerEntryCreate] = []
    in_cost_moves: list[PostingMoveInput] = []
    for (line, item_id, qty, tracking_type, _), out_move in zip(
        expanded, out_cost_moves, strict=True
    ):
        actual_cost = out_cost_by_move_id[out_move.doc_line_id]
        qty_scaled = qty_to_scaled_int(qty)
        unit_cost = MinorMoney((actual_cost * QTY_SCALE) // qty_scaled if qty_scaled > 0 else 0)
        in_move_id = uuid7()
        in_ledger_inputs.append(
            LedgerEntryCreate(
                tenant_id=tenant_id,
                warehouse_id=target_wh_id,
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
            )
        )
        in_cost_moves.append(
            PostingMoveInput(
                warehouse_id=target_wh_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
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
        if parent is None or parent.doc_type != "customerorder" or not parent.applicable:
            continue
        for line in doc.positions:
            key = (doc.warehouse_id, line.assortment_id)
            bal = locked.get(key)
            if bal is not None and bal.reserve_qty > 0:
                release = min(bal.reserve_qty, line.quantity)
                await conn.execute(
                    """
                    UPDATE stock_balances
                    SET reserve_qty = GREATEST(0, reserve_qty - %s)
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (release, tenant_id, doc.warehouse_id, line.assortment_id),
                )
                bal.reserve_qty = bal.reserve_qty - release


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
        for line in doc.positions:
            key = (doc.warehouse_id, line.assortment_id)
            bal = locked.get(key)
            if bal is not None and bal.intransit_qty > 0:
                release = min(bal.intransit_qty, line.quantity)
                await conn.execute(
                    """
                    UPDATE stock_balances
                    SET intransit_qty = GREATEST(0, intransit_qty - %s)
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (release, tenant_id, doc.warehouse_id, line.assortment_id),
                )
                bal.intransit_qty = bal.intransit_qty - release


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
        return

    # Stock-moving document: fetch active ledger rows for this revision before deactivating.
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT warehouse_id, assortment_id, direction, qty_delta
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

        for r in ledger_rows:
            wh_id = r["warehouse_id"]
            item_id = r["assortment_id"]
            delta = Decimal(r["qty_delta"]) * int(r["direction"])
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

    await docs_repo.set_document_applicable(
        conn, tenant_id, doc.id, applicable=False, bump_revision=True
    )
    _ = datetime.now(UTC)
