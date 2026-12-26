"""Document posting, unposting, bundle expansion, overhead allocation, and 3-plane reserves."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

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
    DocumentLineRead,
    DocumentRead,
    DocumentUpdate,
)
from bormosklad.modules.docs.service import allocate_overhead
from bormosklad.modules.iam.rbac import enforce_closed_period
from bormosklad.modules.integrations.marketplaces.state_table import bump_sync_state_in_tx
from bormosklad.modules.integrations.webhooks import enqueue_stock_webhook_deliveries
from bormosklad.modules.inventory.lots_slots import (
    upsert_lot_slot_balances_batch,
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
from bormosklad.services.bridge_sync import maybe_enqueue_bridge_sku_sync

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

INWARD_DOC_TYPES = frozenset({"supply", "enter", "salesreturn", "retailsalesreturn"})
OUTWARD_DOC_TYPES = frozenset(
    {"demand", "loss", "purchasereturn", "retaildemand", "commissionreportin"}
)


async def create_document_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: DocumentCreate,
    *,
    block_reserved_shipment: bool = False,
    disable_webhooks: bool = False,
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
            disable_webhooks=disable_webhooks,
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
    disable_webhooks: bool = False,
) -> DocumentRead:
    """Create a document (idempotent by sync_id) and post it if `applicable=True`."""
    async with tenant_tx(pool, tenant_id) as conn:
        return await create_document_in_tx(
            conn,
            tenant_id,
            payload,
            block_reserved_shipment=block_reserved_shipment,
            disable_webhooks=disable_webhooks,
        )


async def update_document_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
    payload: DocumentUpdate,
    *,
    block_reserved_shipment: bool = False,
    disable_webhooks: bool = False,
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

    if current.applicable and target_applicable:
        _metadata_only = {
            "state_id",
            "doc_number",
            "external_code",
            "owner_id",
            "shared",
            "project_id",
        }
        if current.doc_type not in (
            "commissionreportin",
            "commissionreportout",
            "pricelist",
            "processing",
        ):
            _metadata_only.add("attributes_json")
        changed_fields = payload.model_fields_set - {"applicable"}
        if changed_fields and changed_fields.issubset(_metadata_only):
            updated_meta = await docs_repo.update_document_fields(
                conn, tenant_id, document_id, payload
            )
            return updated_meta

    if current.applicable:
        await unpost_document_in_tx(conn, tenant_id, current, disable_webhooks=disable_webhooks)

    updated = await docs_repo.update_document_fields(conn, tenant_id, document_id, payload)
    if updated is None:
        return None

    if target_applicable:
        await post_document_in_tx(
            conn,
            tenant_id,
            updated,
            block_reserved_shipment=block_reserved_shipment,
            disable_webhooks=disable_webhooks,
        )

    return await docs_repo.get_document_by_id(conn, tenant_id, document_id)


async def update_document(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    document_id: UUID,
    payload: DocumentUpdate,
    *,
    block_reserved_shipment: bool = False,
    disable_webhooks: bool = False,
) -> DocumentRead | None:
    """Update a document honoring `model_fields_set` and re-posting if applicable."""
    async with tenant_tx(pool, tenant_id) as conn:
        return await update_document_in_tx(
            conn,
            tenant_id,
            document_id,
            payload,
            block_reserved_shipment=block_reserved_shipment,
            disable_webhooks=disable_webhooks,
        )


async def delete_document_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
    *,
    disable_webhooks: bool = False,
) -> bool:
    """Unpost (if applicable) and soft-delete a document inside an existing `tenant_tx`."""
    current = await docs_repo.get_document_by_id(conn, tenant_id, document_id)
    if current is None:
        return False
    await enforce_closed_period(conn, tenant_id, current.doc_type, current.moment)
    if current.applicable:
        await unpost_document_in_tx(conn, tenant_id, current, disable_webhooks=disable_webhooks)
    return await docs_repo.soft_delete_document(conn, tenant_id, document_id)


async def delete_document(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    document_id: UUID,
    *,
    disable_webhooks: bool = False,
) -> bool:
    """Unpost (if applicable) and soft-delete a document."""
    async with tenant_tx(pool, tenant_id) as conn:
        return await delete_document_in_tx(
            conn, tenant_id, document_id, disable_webhooks=disable_webhooks
        )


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

    comps_by_bundle: dict[UUID, list[Any]] = {}
    comp_tracking: dict[UUID, str] = {}
    if is_outward_or_move:
        bundle_ids = [lid for lid, m in meta_by_id.items() if m["kind"] == "bundle"]
        if bundle_ids:
            comps_by_bundle = dict(
                await catalog_repo.get_bundle_components_batch(conn, tenant_id, bundle_ids)
            )
            comp_ids = list({c.component_id for comps in comps_by_bundle.values() for c in comps})
            if comp_ids:
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        """
                        SELECT id, tracking_type FROM assortment
                        WHERE tenant_id = %s AND id = ANY(%s)
                        """,
                        (tenant_id, comp_ids),
                    )
                    comp_tracking = {r["id"]: str(r["tracking_type"]) for r in await cur.fetchall()}

    for line in doc.positions:
        meta = meta_by_id.get(line.assortment_id)
        if meta is None:
            raise BormoSkladError(f"Assortment {line.assortment_id} not found", code=3012)
        kind: str = meta["kind"]
        if kind == "service":
            continue
        if kind == "bundle" and is_outward_or_move:
            comps = comps_by_bundle.get(line.assortment_id, [])
            if not comps:
                raise BormoSkladError(f"Bundle {line.assortment_id} has no components", code=3014)
            bundle_ovh = MinorMoney(int(meta.get("bundle_overhead_minor") or 0))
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
    disable_webhooks: bool = False,
) -> None:
    """Post a document inside an active `tenant_tx`."""
    t0 = time.monotonic_ns()
    check_wh_ids = [w for w in (doc.warehouse_id, doc.target_wh_id) if w is not None]
    if check_wh_ids:
        cur_fbo = await conn.execute(
            "SELECT 1 FROM warehouses "
            "WHERE tenant_id = %s AND id = ANY(%s) AND is_fbo_mirror IS TRUE LIMIT 1",
            (tenant_id, check_wh_ids),
        )
        if await cur_fbo.fetchone() is not None:
            raise BormoSkladError(
                "Cannot post manual stock documents to an FBO mirror warehouse",
                code=3045,
            )
    if doc.doc_type == "inventory":
        await _post_inventory_document(conn, tenant_id, doc)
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

    if doc.doc_type == "processing":
        await _post_processing_document(conn, tenant_id, doc)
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

    if doc.doc_type in ("customerorder", "invoiceout", "internalorder"):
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

    if doc.doc_type in ("purchaseorder", "invoicein"):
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

    if doc.doc_type in ("factureout", "facturein"):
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

    if doc.doc_type == "commissionreportout":
        if doc.counterparty_id is not None:
            eff_rate = await _effective_currency_rate_in_tx(conn, tenant_id, doc)
            await _adjust_counterparty_balance_in_tx(
                conn,
                tenant_id,
                doc.counterparty_id,
                _doc_counterparty_balance_delta_minor(doc, effective_rate=eff_rate),
            )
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

    if doc.doc_type == "pricelist":
        await _post_pricelist(conn, tenant_id, doc)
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
        if doc.counterparty_id is not None:
            eff_rate = await _effective_currency_rate_in_tx(conn, tenant_id, doc)
            cp_delta = _doc_counterparty_balance_delta_minor(doc, effective_rate=eff_rate)
            if cp_delta != 0:
                await _adjust_counterparty_balance_in_tx(
                    conn, tenant_id, doc.counterparty_id, cp_delta
                )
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

    # Validate inter-line duplicate tracking codes within the same document
    seen_doc_codes: dict[UUID, set[str]] = {}
    for line, item_id, _, tracking_type, _ in expanded:
        if tracking_type in ("SERIAL", "MARKING") and line.tracking_codes:
            seen_for_item = seen_doc_codes.setdefault(item_id, set())
            for tc in line.tracking_codes:
                if tc in seen_for_item:
                    raise BormoSkladError(
                        f"Duplicate tracking code {tc} across document lines", code=3042
                    )
                seen_for_item.add(tc)

    keys: list[tuple[UUID, UUID]] = []
    for _, item_id, _, _, _ in expanded:
        keys.append((doc.warehouse_id, item_id))
        if doc.doc_type == "move" and doc.target_wh_id is not None:
            keys.append((doc.target_wh_id, item_id))

    locked = await lock_stock_balances(conn, tenant_id, keys)

    # Release linked reserves (demand -> customerorder/invoiceout, move -> internalorder)
    # or intransit (supply -> purchaseorder/invoicein).
    if doc.doc_type in ("demand", "retaildemand", "move"):
        await _release_linked_reserves(conn, tenant_id, doc, locked)
        if doc.doc_type in ("demand", "retaildemand") and block_reserved_shipment:
            requested_by_item: dict[UUID, Decimal] = {}
            for _, item_id, qty, _, _ in expanded:
                requested_by_item[item_id] = requested_by_item.get(item_id, Decimal("0")) + qty
            for item_id, total_req in requested_by_item.items():
                bal = locked[(doc.warehouse_id, item_id)]
                unreserved = bal.stock_qty - bal.reserve_qty
                if unreserved < total_req:
                    raise InsufficientStockError(
                        f"Reserved stock blocks shipment of {item_id}: "
                        f"unreserved={unreserved}, requested={total_req}"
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
        if doc.doc_type not in INWARD_DOC_TYPES and doc.doc_type not in OUTWARD_DOC_TYPES:
            raise BormoSkladError(f"Unsupported doc_type for posting: {doc.doc_type}", code=3001)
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
        if doc.counterparty_id is not None:
            eff_rate = await _effective_currency_rate_in_tx(conn, tenant_id, doc)
            cp_delta = _doc_counterparty_balance_delta_minor(doc, effective_rate=eff_rate)
            if cp_delta != 0:
                await _adjust_counterparty_balance_in_tx(
                    conn, tenant_id, doc.counterparty_id, cp_delta
                )

    await docs_repo.set_document_applicable(conn, tenant_id, doc.id, applicable=True)
    affected_items = list({item_id for _, item_id, _, _, _ in expanded})
    await bump_sync_state_in_tx(conn, tenant_id, doc.warehouse_id, affected_items)
    await enqueue_stock_webhook_deliveries(
        conn,
        tenant_id=tenant_id,
        warehouse_id=doc.warehouse_id,
        assortment_ids=affected_items,
        disable_webhooks=disable_webhooks,
    )
    if doc.doc_type == "move" and doc.target_wh_id is not None:
        await bump_sync_state_in_tx(conn, tenant_id, doc.target_wh_id, affected_items)
        await enqueue_stock_webhook_deliveries(
            conn,
            tenant_id=tenant_id,
            warehouse_id=doc.target_wh_id,
            assortment_ids=affected_items,
            disable_webhooks=disable_webhooks,
        )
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

    item_ids = [line.assortment_id for line in doc.positions]
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, kind, weight_grams, volume_ml FROM assortment
            WHERE tenant_id = %s AND id = ANY(%s)
            """,
            (tenant_id, item_ids),
        )
        dims = {r["id"]: r for r in await cur.fetchall()}
    for line in doc.positions:
        if line.assortment_id not in dims:
            raise BormoSkladError(f"Assortment {line.assortment_id} not found", code=3012)

    if doc.overhead_dist == "price":
        weights = [
            0
            if dims[line.assortment_id]["kind"] == "service"
            else max(
                0,
                (qty_to_scaled_int(line.quantity) * line.price_minor * (10_000 - line.discount_bps))
                // (QTY_SCALE * 10_000),
            )
            for line in doc.positions
        ]
    else:
        col = "weight_grams" if doc.overhead_dist == "weight" else "volume_ml"
        weights = [
            0
            if dims[line.assortment_id]["kind"] == "service"
            else max(
                0,
                (qty_to_scaled_int(line.quantity) * int(dims[line.assortment_id][col]))
                // QTY_SCALE,
            )
            for line in doc.positions
        ]

    if sum(weights) == 0:
        return [0] * len(doc.positions)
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

    lot_slot_updates: list[tuple[UUID, UUID, UUID | None, UUID | None, Decimal]] = []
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
            lot_slot_updates.append(
                (
                    warehouse_id,
                    item_id,
                    line.lot_id,
                    line.slot_id,
                    qty if direction == 1 else -qty,
                )
            )
        move_line_id = uuid7() if item_id != line.assortment_id else line.id
        orig_line_by_move_id[move_line_id] = line.id

        unit_cost: MinorMoney | None = None
        inward_total_cost: MinorMoney | None = None
        if direction == 1:
            if is_return_doc:
                unit_cost = parent_unit_costs.get(item_id)
            else:
                qty_scaled = qty_to_scaled_int(qty)
                ovh = overhead_by_line.get(line.id, 0)
                unit_price_net_dec = (
                    Decimal(line.price_minor)
                    * Decimal(10_000 - line.discount_bps)
                    / Decimal(10_000)
                ) * currency_rate
                unit_price_net = int(
                    unit_price_net_dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                )
                exact_total = int(calc_line_cost_minor(qty, MinorMoney(unit_price_net))) + ovh
                unit_cost = MinorMoney(
                    (exact_total * QTY_SCALE) // qty_scaled if qty_scaled > 0 else 0
                )
                inward_total_cost = MinorMoney(exact_total)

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
                inward_total_cost_minor=inward_total_cost,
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
                inward_total_cost_minor=inward_total_cost,
                tracking_type=tracking_type,  # type: ignore[arg-type]
                is_sales_return=is_return_doc,
            )
        )

    if lot_slot_updates:
        await upsert_lot_slot_balances_batch(conn, tenant_id=tenant_id, entries=lot_slot_updates)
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
    await maybe_enqueue_bridge_sku_sync(
        conn,
        tenant_id,
        list({item_id for _, item_id, _, _, _ in expanded}),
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
    if source_wh_id == target_wh_id and any(
        line.target_slot_id is None or line.target_slot_id == line.slot_id for line in doc.positions
    ):
        raise BormoSkladError(
            "Source and target warehouse cannot be the same without distinct target_slot_id",
            code=3022,
        )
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

    out_lot_slot_updates: list[tuple[UUID, UUID, UUID | None, UUID | None, Decimal]] = []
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
            out_lot_slot_updates.append((source_wh_id, item_id, line.lot_id, line.slot_id, -qty))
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

    if out_lot_slot_updates:
        await upsert_lot_slot_balances_batch(
            conn, tenant_id=tenant_id, entries=out_lot_slot_updates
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

    # Allocate overhead_by_line[line.id] across bundle components proportionally to outward cost.
    indices_by_orig: dict[UUID, list[int]] = {}
    for idx, (line, _, _, _, _) in enumerate(expanded):
        indices_by_orig.setdefault(line.id, []).append(idx)
    component_ovh: list[int] = [0] * len(expanded)
    for orig_id, idxs in indices_by_orig.items():
        total_ovh = overhead_by_line.get(orig_id, 0)
        if total_ovh == 0:
            continue
        if len(idxs) == 1:
            component_ovh[idxs[0]] = total_ovh
        else:
            weights = [
                max(0, int(out_cost_by_move_id[out_cost_moves[i].doc_line_id])) for i in idxs
            ]
            if sum(weights) == 0:
                weights = [max(1, qty_to_scaled_int(expanded[i][2])) for i in idxs]
            shares = allocate_overhead(total_ovh, weights)
            for i, sh in zip(idxs, shares, strict=True):
                component_ovh[i] = sh

    in_ledger_inputs: list[LedgerEntryCreate] = []
    in_cost_moves: list[PostingMoveInput] = []
    in_orig_line_by_move_id: dict[UUID, UUID] = {}
    in_lot_slot_updates: list[tuple[UUID, UUID, UUID | None, UUID | None, Decimal]] = []
    for (line, item_id, qty, tracking_type, _), out_move, share_ovh in zip(
        expanded, out_cost_moves, component_ovh, strict=True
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
        target_slot = line.target_slot_id
        if line.lot_id is not None or target_slot is not None:
            in_lot_slot_updates.append((target_wh_id, item_id, line.lot_id, target_slot, qty))
        actual_cost = out_cost_by_move_id[out_move.doc_line_id]
        exact_in_total = int(actual_cost) + share_ovh
        qty_scaled = qty_to_scaled_int(qty)
        unit_cost = MinorMoney((exact_in_total * QTY_SCALE) // qty_scaled if qty_scaled > 0 else 0)
        in_move_id = uuid7()
        in_orig_line_by_move_id[in_move_id] = line.id
        in_ledger_inputs.append(
            LedgerEntryCreate(
                tenant_id=tenant_id,
                warehouse_id=target_wh_id,
                slot_id=target_slot,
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
                inward_total_cost_minor=MinorMoney(exact_in_total),
                orig_doc_line_id=line.id,
                linked_ledger_seq=out_seq_by_line[out_move.doc_line_id],
            )
        )
        in_cost_moves.append(
            PostingMoveInput(
                warehouse_id=target_wh_id,
                assortment_id=item_id,
                lot_id=line.lot_id,
                slot_id=target_slot,
                expiry_date=expiry_by_lot.get(line.lot_id) if line.lot_id is not None else None,
                doc_line_id=in_move_id,
                direction=1,
                qty=qty,
                inward_unit_cost_minor=unit_cost,
                inward_total_cost_minor=MinorMoney(exact_in_total),
                tracking_type=tracking_type,  # type: ignore[arg-type]
            )
        )

    if in_lot_slot_updates:
        await upsert_lot_slot_balances_batch(conn, tenant_id=tenant_id, entries=in_lot_slot_updates)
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
    await maybe_enqueue_bridge_sku_sync(
        conn,
        tenant_id,
        list({item_id for _, item_id, _, _, _ in expanded}),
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
    await maybe_enqueue_bridge_sku_sync(
        conn, tenant_id, list({ln.assortment_id for ln in doc.positions})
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
        in_qty = (
            line.intransit_qty
            if doc.doc_type == "invoicein"
            else (line.intransit_qty if line.intransit_qty > 0 else line.quantity)
        )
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
    await maybe_enqueue_bridge_sku_sync(
        conn, tenant_id, list({ln.assortment_id for ln in doc.positions})
    )


def _commission_net_delta_minor(doc: DocumentRead) -> int:
    raw_comm = doc.attributes_json.get("commission_minor")
    raw_log = doc.attributes_json.get("logistics_minor")
    if raw_comm is not None:
        commission_minor = int(raw_comm) + (int(raw_log) if raw_log is not None else 0)
    else:
        commission_minor = int(doc.overhead_minor)
    return int(doc.sum_minor) - commission_minor


async def _effective_currency_rate_in_tx(
    conn: AsyncConnection, tenant_id: UUID, doc: DocumentRead
) -> Decimal:
    raw_rate = doc.currency_rate if doc.currency_rate and doc.currency_rate > 0 else Decimal("1")
    cur = await conn.execute(
        "SELECT multiplicity, is_indirect FROM currencies WHERE tenant_id = %s AND code = %s",
        (tenant_id, doc.currency_code),
    )
    row = await cur.fetchone()
    if row is None:
        return raw_rate
    mult = Decimal(int(row[0] or 1))
    is_indirect = bool(row[1])
    if mult <= 0:
        return raw_rate
    if is_indirect:
        return (Decimal("1") / raw_rate) * mult
    return raw_rate / mult


def _doc_counterparty_balance_delta_minor(
    doc: DocumentRead, *, effective_rate: Decimal | None = None
) -> int:
    """Return signed counterparty_balances delta ('debt of counterparty to us').

    + : demand, retaildemand, purchasereturn, commissionreportin (net)
    - : supply, salesreturn, retailsalesreturn, commissionreportout (net)
    """
    if effective_rate is not None:
        rate = effective_rate
    else:
        rate = doc.currency_rate if doc.currency_rate and doc.currency_rate > 0 else Decimal("1")
    base_sum = int(
        (Decimal(int(doc.sum_minor)) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    if doc.doc_type in ("demand", "retaildemand", "purchasereturn"):
        return base_sum
    if doc.doc_type in ("supply", "salesreturn", "retailsalesreturn"):
        return -base_sum
    if doc.doc_type == "commissionreportin":
        return int(
            (Decimal(_commission_net_delta_minor(doc)) * rate).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
    if doc.doc_type == "commissionreportout":
        return -int(
            (Decimal(_commission_net_delta_minor(doc)) * rate).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
    return 0


async def _adjust_counterparty_balance_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    counterparty_id: UUID,
    delta_minor: int,
) -> None:
    if delta_minor == 0:
        return
    await conn.execute(
        """
        INSERT INTO counterparty_balances (
            tenant_id, counterparty_id, balance_minor, updated_at
        )
        VALUES (%s, %s, %s, NOW())
        ON CONFLICT (tenant_id, counterparty_id) DO UPDATE
        SET balance_minor = counterparty_balances.balance_minor + EXCLUDED.balance_minor,
            updated_at = NOW()
        """,
        (tenant_id, counterparty_id, delta_minor),
    )


async def _post_pricelist(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
) -> None:
    if not doc.positions:
        return
    price_type = str(doc.attributes_json.get("price_type") or "default")
    raw_markup = doc.attributes_json.get("markup_bps")
    markup_bps = int(raw_markup) if raw_markup is not None else None

    for line in doc.positions:
        cur = await conn.execute(
            "SELECT buy_price_minor, sale_prices FROM assortment WHERE tenant_id = %s AND id = %s",
            (tenant_id, line.assortment_id),
        )
        row = await cur.fetchone()
        if row is None:
            continue
        buy_minor = int(row[0])
        raw_prices = row[1]
        existing_prices: list[dict[str, Any]] = (
            cast("list[dict[str, Any]]", raw_prices) if isinstance(raw_prices, list) else []
        )
        new_price = int(line.price_minor)
        if new_price <= 0 and markup_bps is not None:
            new_price = (buy_minor * (10_000 + markup_bps)) // 10_000
        if new_price <= 0:
            continue
        updated_prices: list[dict[str, Any]] = []
        replaced = False
        for entry in existing_prices:
            pt = entry.get("priceType")
            pt_name = cast("dict[str, Any]", pt).get("name") if isinstance(pt, dict) else None
            if pt_name == price_type:
                updated_prices.append({**entry, "value": new_price})
                replaced = True
            else:
                updated_prices.append(entry)
        if not replaced:
            updated_prices.append({"priceType": {"name": price_type}, "value": new_price})
        await conn.execute(
            """
            UPDATE assortment
            SET sale_prices = %s,
                updated_at = NOW()
            WHERE tenant_id = %s AND id = %s
            """,
            (Jsonb(updated_prices), tenant_id, line.assortment_id),
        )


async def _expand_order_commitments(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
    commitment_type: str,
) -> dict[UUID, Decimal]:
    """Expand order/shipment lines (including bundles) into `{assortment_id: qty}`."""
    raw_qtys: dict[UUID, Decimal] = {}
    for line in doc.positions:
        if commitment_type == "RESERVE" and doc.doc_type in (
            "customerorder",
            "invoiceout",
            "internalorder",
        ):
            q = line.quantity if doc.reserve_mode == "ALL" else line.reserve_qty
        elif commitment_type == "INTRANSIT" and doc.doc_type == "purchaseorder":
            q = line.intransit_qty if line.intransit_qty > 0 else line.quantity
        elif commitment_type == "INTRANSIT" and doc.doc_type == "invoicein":
            q = line.intransit_qty
        else:
            q = line.quantity
        if q > 0:
            raw_qtys[line.assortment_id] = raw_qtys.get(line.assortment_id, Decimal("0")) + q
    if not raw_qtys:
        return {}
    item_ids = list(raw_qtys.keys())
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id, kind FROM assortment WHERE tenant_id = %s AND id = ANY(%s)",
            (tenant_id, item_ids),
        )
        kind_by_id = {r["id"]: r["kind"] for r in await cur.fetchall()}
    bundle_ids = [item_id for item_id in item_ids if kind_by_id.get(item_id) == "bundle"]
    comps_by_bundle = (
        await catalog_repo.get_bundle_components_batch(conn, tenant_id, bundle_ids)
        if bundle_ids
        else {}
    )
    out: dict[UUID, Decimal] = {}
    for item_id, q in raw_qtys.items():
        kind = kind_by_id.get(item_id)
        if kind is None or kind == "service":
            continue
        if kind == "bundle":
            for comp in comps_by_bundle.get(item_id, []):
                out[comp.component_id] = (
                    out.get(comp.component_id, Decimal("0")) + q * comp.quantity
                )
        else:
            out[item_id] = out.get(item_id, Decimal("0")) + q
    return out


async def _get_already_released_commitments(
    conn: AsyncConnection,
    tenant_id: UUID,
    order_doc_id: UUID,
    warehouse_id: UUID,
    commitment_type: str,
) -> dict[UUID, Decimal]:
    cur = await conn.execute(
        """
        SELECT assortment_id, COALESCE(SUM(released_qty), 0)
        FROM document_commitment_releases
        WHERE tenant_id = %s
          AND order_doc_id = %s
          AND warehouse_id = %s
          AND commitment_type = %s
        GROUP BY assortment_id
        """,
        (tenant_id, order_doc_id, warehouse_id, commitment_type),
    )
    return {r[0]: Decimal(r[1]) for r in await cur.fetchall()}


async def _release_linked_reserves(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
    locked: dict[tuple[UUID, UUID], StockBalanceRead],
) -> None:
    links = await docs_repo.get_parent_links(conn, tenant_id, doc.id)
    if not links or doc.warehouse_id is None:
        return
    demand_items = await _expand_order_commitments(conn, tenant_id, doc, "RESERVE")
    if not demand_items:
        return
    for link in links:
        parent = await docs_repo.get_document_by_id(conn, tenant_id, link.parent_doc_id)
        if (
            parent is None
            or parent.doc_type not in ("customerorder", "invoiceout", "internalorder")
            or not parent.applicable
            or parent.reserve_mode == "NONE"
            or parent.warehouse_id != doc.warehouse_id
        ):
            continue
        order_reserved = await _expand_order_commitments(conn, tenant_id, parent, "RESERVE")
        already_released = await _get_already_released_commitments(
            conn, tenant_id, parent.id, doc.warehouse_id, "RESERVE"
        )
        for item_id, total_req in demand_items.items():
            key = (doc.warehouse_id, item_id)
            bal = locked.get(key)
            remaining_order_res = max(
                Decimal("0"),
                order_reserved.get(item_id, Decimal("0"))
                - already_released.get(item_id, Decimal("0")),
            )
            if bal is not None and bal.reserve_qty > 0 and remaining_order_res > 0:
                release = min(bal.reserve_qty, total_req, remaining_order_res)
                if release <= 0:
                    continue
                await conn.execute(
                    """
                    UPDATE stock_balances
                    SET reserve_qty = GREATEST(0, reserve_qty - %s)
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (release, tenant_id, doc.warehouse_id, item_id),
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
                    (tenant_id, doc.id, parent.id, doc.warehouse_id, item_id, release),
                )
                bal.reserve_qty = bal.reserve_qty - release
                demand_items[item_id] = total_req - release


async def _release_linked_intransit(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
    locked: dict[tuple[UUID, UUID], StockBalanceRead],
) -> None:
    links = await docs_repo.get_parent_links(conn, tenant_id, doc.id)
    if not links or doc.warehouse_id is None:
        return
    supply_items = await _expand_order_commitments(conn, tenant_id, doc, "INTRANSIT")
    if not supply_items:
        return
    for link in links:
        parent = await docs_repo.get_document_by_id(conn, tenant_id, link.parent_doc_id)
        if (
            parent is None
            or parent.doc_type not in ("purchaseorder", "invoicein")
            or not parent.applicable
            or parent.warehouse_id != doc.warehouse_id
        ):
            continue
        order_intransit = await _expand_order_commitments(conn, tenant_id, parent, "INTRANSIT")
        already_released = await _get_already_released_commitments(
            conn, tenant_id, parent.id, doc.warehouse_id, "INTRANSIT"
        )
        for item_id, total_in in supply_items.items():
            key = (doc.warehouse_id, item_id)
            bal = locked.get(key)
            remaining_order_in = max(
                Decimal("0"),
                order_intransit.get(item_id, Decimal("0"))
                - already_released.get(item_id, Decimal("0")),
            )
            if bal is not None and bal.intransit_qty > 0 and remaining_order_in > 0:
                release = min(bal.intransit_qty, total_in, remaining_order_in)
                if release <= 0:
                    continue
                await conn.execute(
                    """
                    UPDATE stock_balances
                    SET intransit_qty = GREATEST(0, intransit_qty - %s)
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (release, tenant_id, doc.warehouse_id, item_id),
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
                    (tenant_id, doc.id, parent.id, doc.warehouse_id, item_id, release),
                )
                bal.intransit_qty = bal.intransit_qty - release
                supply_items[item_id] = total_in - release


async def unpost_document_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
    *,
    disable_webhooks: bool = False,
) -> None:
    """Unpost a document: deactivate ledger revision, reverse commitments, enqueue replay."""
    if doc.doc_type in ("customerorder", "invoiceout", "internalorder"):
        if doc.warehouse_id is not None and doc.reserve_mode != "NONE":
            order_items = await _expand_order_commitments(conn, tenant_id, doc, "RESERVE")
            if order_items:
                already_released = await _get_already_released_commitments(
                    conn, tenant_id, doc.id, doc.warehouse_id, "RESERVE"
                )
                keys = [(doc.warehouse_id, item_id) for item_id in order_items]
                await lock_stock_balances(conn, tenant_id, keys)
                for item_id, res_qty in order_items.items():
                    unreleased = max(
                        Decimal("0"), res_qty - already_released.get(item_id, Decimal("0"))
                    )
                    if unreleased > 0:
                        await conn.execute(
                            """
                            UPDATE stock_balances
                            SET reserve_qty = GREATEST(0, reserve_qty - %s)
                            WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                            """,
                            (unreleased, tenant_id, doc.warehouse_id, item_id),
                        )
                await bump_sync_state_in_tx(
                    conn, tenant_id, doc.warehouse_id, list(order_items.keys())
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
        await maybe_enqueue_bridge_sku_sync(
            conn, tenant_id, list({ln.assortment_id for ln in doc.positions})
        )
        return

    if doc.doc_type in ("factureout", "facturein", "pricelist"):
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
        return

    if doc.doc_type == "commissionreportout":
        if doc.counterparty_id is not None:
            eff_rate = await _effective_currency_rate_in_tx(conn, tenant_id, doc)
            await _adjust_counterparty_balance_in_tx(
                conn,
                tenant_id,
                doc.counterparty_id,
                -_doc_counterparty_balance_delta_minor(doc, effective_rate=eff_rate),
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
        return

    if doc.doc_type in ("purchaseorder", "invoicein"):
        if doc.warehouse_id is not None:
            order_items = await _expand_order_commitments(conn, tenant_id, doc, "INTRANSIT")
            if order_items:
                already_released = await _get_already_released_commitments(
                    conn, tenant_id, doc.id, doc.warehouse_id, "INTRANSIT"
                )
                keys = [(doc.warehouse_id, item_id) for item_id in order_items]
                await lock_stock_balances(conn, tenant_id, keys)
                for item_id, in_qty in order_items.items():
                    unreleased = max(
                        Decimal("0"), in_qty - already_released.get(item_id, Decimal("0"))
                    )
                    if unreleased > 0:
                        await conn.execute(
                            """
                            UPDATE stock_balances
                            SET intransit_qty = GREATEST(0, intransit_qty - %s)
                            WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                            """,
                            (unreleased, tenant_id, doc.warehouse_id, item_id),
                        )
                await bump_sync_state_in_tx(
                    conn, tenant_id, doc.warehouse_id, list(order_items.keys())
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
        await maybe_enqueue_bridge_sku_sync(
            conn, tenant_id, list({ln.assortment_id for ln in doc.positions})
        )
        return

    # Stock-moving document: fetch active ledger rows and commitment releases before locking once.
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

    all_keys = [(r["warehouse_id"], r["assortment_id"]) for r in ledger_rows] + [
        (r["warehouse_id"], r["assortment_id"]) for r in releases
    ]
    if all_keys:
        await lock_stock_balances(conn, tenant_id, all_keys)

    if ledger_rows:
        _, stock_policy = await _get_tenant_settings(conn, tenant_id)
        await deactivate_document_ledger_revision(conn, tenant_id, doc.id, doc.revision)

        if stock_policy == "STRICT_BLOCK":
            inward_keys = {
                (r["warehouse_id"], r["assortment_id"])
                for r in ledger_rows
                if int(r["direction"]) == 1
            }
            for wh_id, item_id in sorted(inward_keys):
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        """
                        SELECT COALESCE(MIN(running_qty), 0) AS min_running_qty
                        FROM (
                            SELECT
                                moment,
                                SUM(CASE WHEN direction = 1 THEN qty_delta ELSE -qty_delta END)
                                    OVER (ORDER BY moment ASC, seq_id ASC) AS running_qty
                            FROM stock_ledger
                            WHERE tenant_id = %s
                              AND warehouse_id = %s
                              AND assortment_id = %s
                              AND is_active = TRUE
                        ) s
                        WHERE moment >= %s
                        """,
                        (tenant_id, wh_id, item_id, doc.moment),
                    )
                    min_row = await cur.fetchone()
                min_running = Decimal(min_row["min_running_qty"]) if min_row else Decimal("0")
                if min_running < 0:
                    raise InsufficientStockError(
                        f"Cannot unpost inward document under STRICT_BLOCK: "
                        f"assortment {item_id} in warehouse {wh_id} would drop to {min_running}"
                    )

        sync_by_wh: dict[UUID, list[UUID]] = {}
        delta_by_key: dict[tuple[UUID, UUID], Decimal] = {}
        unpost_lot_slot_updates: list[tuple[UUID, UUID, UUID | None, UUID | None, Decimal]] = []
        for r in ledger_rows:
            wh_id = r["warehouse_id"]
            item_id = r["assortment_id"]
            delta = Decimal(r["qty_delta"]) * int(r["direction"])
            if r["lot_id"] is not None or r["slot_id"] is not None:
                unpost_lot_slot_updates.append((wh_id, item_id, r["lot_id"], r["slot_id"], -delta))
            delta_by_key[(wh_id, item_id)] = (
                delta_by_key.get((wh_id, item_id), Decimal("0")) + delta
            )
        if unpost_lot_slot_updates:
            await upsert_lot_slot_balances_batch(
                conn, tenant_id=tenant_id, entries=unpost_lot_slot_updates
            )

        for (wh_id, item_id), total_delta in sorted(delta_by_key.items()):
            await conn.execute(
                """
                UPDATE stock_balances
                SET
                    stock_qty = stock_qty - %s,
                    recalc_from = COALESCE(LEAST(recalc_from, %s), %s)
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                """,
                (total_delta, doc.moment, doc.moment, tenant_id, wh_id, item_id),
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
            await enqueue_stock_webhook_deliveries(
                conn,
                tenant_id=tenant_id,
                warehouse_id=wh_id,
                assortment_ids=item_ids,
                disable_webhooks=disable_webhooks,
            )
        all_unposted_items = list({iid for ids in sync_by_wh.values() for iid in ids})
        await maybe_enqueue_bridge_sku_sync(conn, tenant_id, all_unposted_items)

    if releases:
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

    if doc.counterparty_id is not None:
        eff_rate = await _effective_currency_rate_in_tx(conn, tenant_id, doc)
        cp_delta = _doc_counterparty_balance_delta_minor(doc, effective_rate=eff_rate)
        if cp_delta != 0:
            await _adjust_counterparty_balance_in_tx(
                conn, tenant_id, doc.counterparty_id, -cp_delta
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


async def _post_inventory_document(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
) -> None:
    if doc.warehouse_id is None:
        raise BormoSkladError("Document inventory requires warehouse_id", code=3020)
    if not doc.positions:
        return

    costing_method, stock_policy = await _get_tenant_settings(conn, tenant_id)
    locked = await lock_stock_balances(
        conn,
        tenant_id,
        [(doc.warehouse_id, ln.assortment_id) for ln in doc.positions],
    )

    ledger_inputs: list[LedgerEntryCreate] = []
    cost_moves: list[PostingMoveInput] = []
    lot_slot_updates: list[tuple[UUID, UUID, UUID | None, UUID | None, Decimal]] = []

    for line in doc.positions:
        if line.slot_id is not None:
            cur_slot = await conn.execute(
                """
                SELECT COALESCE(SUM(direction * qty_delta), 0)
                FROM stock_ledger
                WHERE tenant_id = %s
                  AND warehouse_id = %s
                  AND assortment_id = %s
                  AND slot_id = %s
                  AND lot_id IS NOT DISTINCT FROM %s
                  AND moment <= %s
                  AND is_active = TRUE
                """,
                (
                    tenant_id,
                    doc.warehouse_id,
                    line.assortment_id,
                    line.slot_id,
                    line.lot_id,
                    doc.moment,
                ),
            )
            slot_row = await cur_slot.fetchone()
            expected_qty = Decimal(slot_row[0]) if slot_row is not None else Decimal("0")
        else:
            cur_led = await conn.execute(
                """
                SELECT COALESCE(SUM(direction * qty_delta), 0)
                FROM stock_ledger
                WHERE tenant_id = %s
                  AND warehouse_id = %s
                  AND assortment_id = %s
                  AND moment <= %s
                  AND is_active = TRUE
                """,
                (tenant_id, doc.warehouse_id, line.assortment_id, doc.moment),
            )
            led_row = await cur_led.fetchone()
            expected_qty = Decimal(led_row[0]) if led_row is not None else Decimal("0")

        delta = line.quantity - expected_qty
        if delta == Decimal("0"):
            continue
        direction = 1 if delta > Decimal("0") else -1
        abs_qty = Qty(abs(delta))
        unit_cost = line.price_minor if direction == 1 else None
        total_cost = calc_line_cost_minor(abs_qty, line.price_minor) if direction == 1 else None

        if line.lot_id is not None or line.slot_id is not None:
            lot_slot_updates.append(
                (
                    doc.warehouse_id,
                    line.assortment_id,
                    line.lot_id,
                    line.slot_id,
                    delta,
                )
            )
        ledger_inputs.append(
            LedgerEntryCreate(
                tenant_id=tenant_id,
                warehouse_id=doc.warehouse_id,
                slot_id=line.slot_id,
                assortment_id=line.assortment_id,
                lot_id=line.lot_id,
                document_id=doc.id,
                doc_line_id=line.id,
                doc_revision=doc.revision,
                doc_type="inventory",
                moment=doc.moment,
                direction=direction,
                qty_delta=abs_qty,
                inward_unit_cost_minor=unit_cost,
                inward_total_cost_minor=total_cost,
                orig_doc_line_id=line.id,
            )
        )
        cost_moves.append(
            PostingMoveInput(
                warehouse_id=doc.warehouse_id,
                assortment_id=line.assortment_id,
                lot_id=line.lot_id,
                slot_id=line.slot_id,
                expiry_date=None,
                doc_line_id=line.id,
                direction=direction,
                qty=abs_qty,
                inward_unit_cost_minor=unit_cost,
                inward_total_cost_minor=total_cost,
                tracking_type="NONE",
                is_sales_return=False,
            )
        )

    if not ledger_inputs:
        return

    if lot_slot_updates:
        await upsert_lot_slot_balances_batch(conn, tenant_id=tenant_id, entries=lot_slot_updates)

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
    if cost_out.line_results:
        await conn.execute(
            """
            UPDATE stock_ledger AS sl
            SET computed_cost_minor = v.cost_minor
            FROM unnest(%s::bigint[], %s::bigint[]) AS v(seq_id, cost_minor)
            WHERE sl.tenant_id = %s AND sl.seq_id = v.seq_id
            """,
            (
                [seq_by_line[r.doc_line_id] for r in cost_out.line_results],
                [r.computed_cost_minor for r in cost_out.line_results],
                tenant_id,
            ),
        )
        await conn.execute(
            """
            UPDATE document_lines AS dl
            SET computed_cost_minor = v.cost_minor, has_negative_cost = v.has_neg
            FROM unnest(%s::uuid[], %s::bigint[], %s::boolean[]) AS v(line_id, cost_minor, has_neg)
            WHERE dl.tenant_id = %s AND dl.id = v.line_id
            """,
            (
                [r.doc_line_id for r in cost_out.line_results],
                [r.computed_cost_minor for r in cost_out.line_results],
                [r.has_negative_cost for r in cost_out.line_results],
                tenant_id,
            ),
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
    await bump_sync_state_in_tx(
        conn,
        tenant_id,
        doc.warehouse_id,
        list({ln.assortment_id for ln in doc.positions}),
    )
    await maybe_enqueue_bridge_sku_sync(
        conn,
        tenant_id,
        list({ln.assortment_id for ln in doc.positions}),
    )


async def _post_processing_document(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc: DocumentRead,
) -> None:
    if doc.warehouse_id is None:
        raise BormoSkladError("Document processing requires warehouse_id", code=3020)
    target_wh_id = doc.target_wh_id or doc.warehouse_id

    materials: list[tuple[UUID, Qty]] = []
    products: list[tuple[UUID, Qty, int]] = []
    plan_overhead = MinorMoney(0)

    raw_plan_id = doc.attributes_json.get("plan_id")
    if raw_plan_id is not None:
        plan_uuid = UUID(str(raw_plan_id))
        vol = Decimal(str(doc.attributes_json.get("volume", "1")))
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT * FROM processing_plans WHERE tenant_id = %s AND id = %s",
                (tenant_id, plan_uuid),
            )
            p_row = await cur.fetchone()
            if p_row is None:
                raise BormoSkladError(f"Processing plan {plan_uuid} not found", code=3061)
            await cur.execute(
                "SELECT COALESCE(SUM(labor_cost_minor), 0) AS labor_sum "
                "FROM processing_stages WHERE tenant_id = %s AND plan_id = %s",
                (tenant_id, plan_uuid),
            )
            s_row = await cur.fetchone()
            labor_sum = int(s_row["labor_sum"]) if s_row is not None else 0
            plan_overhead = MinorMoney(int(p_row["processing_overhead_minor"]) + labor_sum)
            materials = [
                (UUID(str(m["assortment_id"])), Qty(Decimal(str(m["quantity"])) * vol))
                for m in p_row["materials_json"]
            ]
            products = [
                (
                    UUID(str(p["assortment_id"])),
                    Qty(Decimal(str(p["quantity"])) * vol),
                    int(p.get("cost_weight", 100)),
                )
                for p in p_row["products_json"]
            ]
    else:
        for m in doc.attributes_json.get("materials", []):
            materials.append((UUID(str(m["assortment_id"])), Qty(Decimal(str(m["quantity"])))))
        raw_prods = doc.attributes_json.get("products")
        if raw_prods:
            for p in raw_prods:
                products.append(
                    (
                        UUID(str(p["assortment_id"])),
                        Qty(Decimal(str(p["quantity"]))),
                        int(p.get("cost_weight", 100)),
                    )
                )
        else:
            products = [(ln.assortment_id, Qty(ln.quantity), 100) for ln in doc.positions]

    all_keys: list[tuple[UUID, UUID]] = [(doc.warehouse_id, m_id) for m_id, _ in materials] + [
        (target_wh_id, p_id) for p_id, _, _ in products
    ]
    if not all_keys:
        return

    costing_method, stock_policy = await _get_tenant_settings(conn, tenant_id)
    locked = await lock_stock_balances(conn, tenant_id, all_keys)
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

    total_input_cost = MinorMoney(0)
    if materials:
        mat_ledger: list[LedgerEntryCreate] = []
        mat_moves: list[PostingMoveInput] = []
        for m_id, m_qty in materials:
            syn_id = uuid7()
            mat_ledger.append(
                LedgerEntryCreate(
                    tenant_id=tenant_id,
                    warehouse_id=doc.warehouse_id,
                    slot_id=None,
                    assortment_id=m_id,
                    lot_id=None,
                    document_id=doc.id,
                    doc_line_id=syn_id,
                    doc_revision=doc.revision,
                    doc_type="processing",
                    moment=doc.moment,
                    direction=-1,
                    qty_delta=m_qty,
                    inward_unit_cost_minor=None,
                    inward_total_cost_minor=None,
                    orig_doc_line_id=syn_id,
                )
            )
            mat_moves.append(
                PostingMoveInput(
                    warehouse_id=doc.warehouse_id,
                    assortment_id=m_id,
                    lot_id=None,
                    slot_id=None,
                    expiry_date=None,
                    doc_line_id=syn_id,
                    direction=-1,
                    qty=m_qty,
                    inward_unit_cost_minor=None,
                    inward_total_cost_minor=None,
                    tracking_type="NONE",
                    is_sales_return=False,
                )
            )
        appended_mat = await append_ledger_entries(conn, mat_ledger)
        mat_seq = {e.doc_line_id: e.seq_id for e in appended_mat}
        mat_out = await post_costing_moves(
            conn,
            tenant_id=tenant_id,
            moment=doc.moment,
            costing_method=costing_method,
            stock_policy=stock_policy,
            moves=mat_moves,
            balances=snaps,
            ledger_seq_by_line=mat_seq,
        )
        await conn.execute(
            """
            UPDATE stock_ledger AS sl
            SET computed_cost_minor = v.cost_minor
            FROM unnest(%s::bigint[], %s::bigint[]) AS v(seq_id, cost_minor)
            WHERE sl.tenant_id = %s AND sl.seq_id = v.seq_id
            """,
            (
                [mat_seq[r.doc_line_id] for r in mat_out.line_results],
                [r.computed_cost_minor for r in mat_out.line_results],
                tenant_id,
            ),
        )
        total_input_cost = MinorMoney(sum(int(r.computed_cost_minor) for r in mat_out.line_results))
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
                for b in mat_out.updated_balances
            ],
        )
        for b in mat_out.updated_balances:
            snaps[(b.warehouse_id, b.assortment_id)] = CostBalanceSnapshot(
                warehouse_id=b.warehouse_id,
                assortment_id=b.assortment_id,
                stock_qty=b.stock_qty,
                total_cost_minor=b.total_cost_minor,
                last_moment=b.last_moment,
                recalc_from=b.recalc_from,
            )

    if products:
        total_ovh = MinorMoney(int(doc.overhead_minor) + int(plan_overhead))
        allocated = allocate_processing_output_costs(
            total_input_cost,
            total_ovh,
            [q for _, q, _ in products],
            [w for _, _, w in products],
            mode=(
                "weighted" if doc.attributes_json.get("cost_mode") == "weighted" else "remap_equal"
            ),
        )
        prod_ledger: list[LedgerEntryCreate] = []
        prod_moves: list[PostingMoveInput] = []
        for (p_id, p_qty, _), alloc_cost in zip(products, allocated, strict=True):
            syn_id = uuid7()
            q_scaled = qty_to_scaled_int(p_qty)
            unit_cost = MinorMoney((int(alloc_cost) * QTY_SCALE) // q_scaled if q_scaled > 0 else 0)
            prod_ledger.append(
                LedgerEntryCreate(
                    tenant_id=tenant_id,
                    warehouse_id=target_wh_id,
                    slot_id=None,
                    assortment_id=p_id,
                    lot_id=None,
                    document_id=doc.id,
                    doc_line_id=syn_id,
                    doc_revision=doc.revision,
                    doc_type="processing",
                    moment=doc.moment,
                    direction=1,
                    qty_delta=p_qty,
                    inward_unit_cost_minor=unit_cost,
                    inward_total_cost_minor=alloc_cost,
                    orig_doc_line_id=syn_id,
                )
            )
            prod_moves.append(
                PostingMoveInput(
                    warehouse_id=target_wh_id,
                    assortment_id=p_id,
                    lot_id=None,
                    slot_id=None,
                    expiry_date=None,
                    doc_line_id=syn_id,
                    direction=1,
                    qty=p_qty,
                    inward_unit_cost_minor=unit_cost,
                    inward_total_cost_minor=alloc_cost,
                    tracking_type="NONE",
                    is_sales_return=False,
                )
            )
        appended_prod = await append_ledger_entries(conn, prod_ledger)
        prod_seq = {e.doc_line_id: e.seq_id for e in appended_prod}
        prod_out = await post_costing_moves(
            conn,
            tenant_id=tenant_id,
            moment=doc.moment,
            costing_method=costing_method,
            stock_policy=stock_policy,
            moves=prod_moves,
            balances=snaps,
            ledger_seq_by_line=prod_seq,
        )
        await conn.execute(
            """
            UPDATE stock_ledger AS sl
            SET computed_cost_minor = v.cost_minor
            FROM unnest(%s::bigint[], %s::bigint[]) AS v(seq_id, cost_minor)
            WHERE sl.tenant_id = %s AND sl.seq_id = v.seq_id
            """,
            (
                [prod_seq[r.doc_line_id] for r in prod_out.line_results],
                [r.computed_cost_minor for r in prod_out.line_results],
                tenant_id,
            ),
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
                for b in prod_out.updated_balances
            ],
        )

    if materials:
        await bump_sync_state_in_tx(
            conn, tenant_id, doc.warehouse_id, list({m_id for m_id, _ in materials})
        )
    if products:
        await bump_sync_state_in_tx(
            conn, tenant_id, target_wh_id, list({p_id for p_id, _, _ in products})
        )
    proc_items = list({m_id for m_id, _ in materials} | {p_id for p_id, _, _ in products})
    await maybe_enqueue_bridge_sku_sync(conn, tenant_id, proc_items)


async def execute_production_task(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    task_id: UUID,
    *,
    mode: str = "weighted",
) -> ProductionTaskRead:
    """Execute a production task atomically via a single unified `processing` document."""
    async with tenant_tx(pool, tenant_id) as conn:
        bundle = await get_production_task_bundle_in_tx(conn, tenant_id, task_id)
        if bundle is None:
            raise BormoSkladError(f"Production task {task_id} not found", code=3060)
        task, plan, _labor_sum = bundle
        if task.status == "DONE":
            return task

        await create_document_in_tx(
            conn,
            tenant_id,
            DocumentCreate(
                doc_type="processing",
                doc_number=f"MRP-{str(task.id)[:8]}",
                applicable=True,
                organization_id=task.organization_id,
                warehouse_id=task.warehouse_id,
                target_wh_id=task.target_wh_id,
                attributes_json={
                    "plan_id": str(plan.id),
                    "volume": str(task.volume),
                    "production_task_id": str(task.id),
                    "alloc_mode": "remap_equal" if mode == "remap_equal" else "weighted",
                },
                positions=[],
            ),
        )

        return await mark_production_task_done_in_tx(conn, tenant_id, task_id)
