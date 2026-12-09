"""SQLAlchemy Core + psycopg3 repository for append-only stock_ledger & deterministic locking."""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from psycopg.rows import dict_row
from sqlalchemy.dialects import postgresql

from bormosklad.core.db import execute_sa, fetch_all_sa
from bormosklad.modules.inventory.schemas import (
    LedgerEntryCreate,
    LedgerEntryRead,
    StockBalanceRead,
    StockBalanceUpdate,
)
from bormosklad.modules.inventory.tables import stock_balances_table, stock_ledger_table

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from psycopg import AsyncConnection


async def lock_stock_balances(
    conn: AsyncConnection,
    tenant_id: UUID,
    keys: Sequence[tuple[UUID, UUID]],
) -> dict[tuple[UUID, UUID], StockBalanceRead]:
    """Deterministically initialize and lock `stock_balances` rows in UUID lexicographical order.

    INVARIANT: Always sorts `(warehouse_id, assortment_id)` before `SELECT ... FOR UPDATE`
    to eliminate AB-BA deadlocks across concurrent document postings.
    """
    sorted_keys = sorted(set(keys))
    if not sorted_keys:
        return {}

    init_rows = [
        {
            "tenant_id": tenant_id,
            "warehouse_id": wh_id,
            "assortment_id": item_id,
            "stock_qty": 0,
            "reserve_qty": 0,
            "intransit_qty": 0,
            "total_cost_minor": 0,
        }
        for wh_id, item_id in sorted_keys
    ]
    init_stmt = (
        postgresql.insert(stock_balances_table)
        .values(init_rows)
        .on_conflict_do_nothing(
            index_elements=["tenant_id", "warehouse_id", "assortment_id"],
        )
    )
    await execute_sa(conn, init_stmt)

    wh_ids = [wh_id for wh_id, _ in sorted_keys]
    item_ids = [item_id for _, item_id in sorted_keys]
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT sb.*
            FROM stock_balances AS sb
            JOIN unnest(%s::uuid[], %s::uuid[]) AS k(warehouse_id, assortment_id)
              ON sb.warehouse_id = k.warehouse_id
             AND sb.assortment_id = k.assortment_id
            WHERE sb.tenant_id = %s
            ORDER BY sb.warehouse_id ASC, sb.assortment_id ASC
            FOR UPDATE OF sb
            """,
            (wh_ids, item_ids, tenant_id),
        )
        rows = await cur.fetchall()
    return {
        (row["warehouse_id"], row["assortment_id"]): StockBalanceRead.model_validate(row)
        for row in rows
    }


async def append_ledger_entries(
    conn: AsyncConnection,
    entries: Sequence[LedgerEntryCreate],
) -> list[LedgerEntryRead]:
    """Append immutable rows to `stock_ledger` (strictly INSERT-only)."""
    if not entries:
        return []

    values = [
        {
            "tenant_id": entry.tenant_id,
            "warehouse_id": entry.warehouse_id,
            "slot_id": entry.slot_id,
            "assortment_id": entry.assortment_id,
            "lot_id": entry.lot_id,
            "document_id": entry.document_id,
            "doc_line_id": entry.doc_line_id,
            "doc_revision": entry.doc_revision,
            "doc_type": entry.doc_type,
            "moment": entry.moment,
            "direction": entry.direction,
            "qty_delta": entry.qty_delta,
            "inward_unit_cost_minor": entry.inward_unit_cost_minor,
            "inward_total_cost_minor": entry.inward_total_cost_minor,
            "computed_cost_minor": entry.computed_cost_minor,
            "has_negative_cost": False,
            "is_active": True,
            "orig_doc_line_id": entry.orig_doc_line_id,
            "linked_ledger_seq": entry.linked_ledger_seq,
        }
        for entry in entries
    ]
    stmt = sa.insert(stock_ledger_table).values(values).returning(*stock_ledger_table.c)
    rows = await fetch_all_sa(conn, stmt)
    return [LedgerEntryRead.model_validate(r) for r in rows]


async def deactivate_document_ledger_revision(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
    revision: int,
) -> int:
    """Mark prior `stock_ledger` rows inactive when unposting or re-editing a document."""
    stmt = (
        sa.update(stock_ledger_table)
        .where(
            stock_ledger_table.c.tenant_id == tenant_id,
            stock_ledger_table.c.document_id == document_id,
            stock_ledger_table.c.doc_revision == revision,
            stock_ledger_table.c.is_active.is_(True),
        )
        .values(is_active=False)
    )
    return await execute_sa(conn, stmt)


async def update_stock_balances_batch(
    conn: AsyncConnection,
    tenant_id: UUID,
    updates: Sequence[StockBalanceUpdate],
) -> None:
    """Batch-update `stock_balances` using `UNNEST` in a single round-trip."""
    if not updates:
        return

    wh_ids = [u.warehouse_id for u in updates]
    item_ids = [u.assortment_id for u in updates]
    qtys = [u.stock_qty for u in updates]
    costs = [u.total_cost_minor for u in updates]
    last_moments = [u.last_moment for u in updates]
    recalc_froms = [u.recalc_from for u in updates]

    await conn.execute(
        """
        UPDATE stock_balances AS sb
        SET
            stock_qty = v.stock_qty,
            total_cost_minor = v.total_cost_minor,
            last_moment = v.last_moment,
            recalc_from = v.recalc_from
        FROM unnest(
            %s::uuid[],
            %s::uuid[],
            %s::numeric(18,6)[],
            %s::bigint[],
            %s::timestamptz[],
            %s::timestamptz[]
        ) AS v(warehouse_id, assortment_id, stock_qty, total_cost_minor, last_moment, recalc_from)
        WHERE sb.tenant_id = %s
          AND sb.warehouse_id = v.warehouse_id
          AND sb.assortment_id = v.assortment_id
        """,
        (wh_ids, item_ids, qtys, costs, last_moments, recalc_froms, tenant_id),
    )
