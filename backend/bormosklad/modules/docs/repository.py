"""SQLAlchemy Core + psycopg3 repository for documents, lines, links, and states."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from psycopg.types.json import Jsonb
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import insert as pg_insert

from bormosklad.core.db import execute_sa, fetch_all_sa, fetch_one_sa
from bormosklad.core.money import QTY_SCALE, MinorMoney, qty_to_scaled_int
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.docs.schemas import (
    DocumentCreate,
    DocumentLineCreate,
    DocumentLineRead,
    DocumentLinkRead,
    DocumentRead,
    DocumentStateCreate,
    DocumentStateRead,
    DocumentUpdate,
)
from bormosklad.modules.docs.tables import (
    document_lines_table,
    document_links_table,
    document_states_table,
    documents_table,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from psycopg import AsyncConnection


def calc_line_sum_minor(
    line: DocumentLineCreate | DocumentLineRead,
    *,
    vat_enabled: bool = False,
    vat_included: bool = True,
) -> MinorMoney:
    """Compute line monetary total in MinorMoney (integer fixed-point, zero float)."""
    qty_scaled = qty_to_scaled_int(line.quantity)
    gross = (qty_scaled * line.price_minor + (QTY_SCALE // 2)) // QTY_SCALE
    net = (
        (gross * (10_000 - line.discount_bps) + 5_000) // 10_000 if line.discount_bps > 0 else gross
    )
    if vat_enabled and not vat_included and line.vat_rate > 0:
        net = (net * (100 + line.vat_rate) + 50) // 100
    return MinorMoney(net)


async def get_document_by_sync_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc_type: str,
    sync_id: UUID,
) -> DocumentRead | None:
    stmt = sa.select(documents_table).where(
        documents_table.c.tenant_id == tenant_id,
        documents_table.c.doc_type == doc_type,
        documents_table.c.sync_id == sync_id,
        documents_table.c.deleted_at.is_(None),
    )
    row = await fetch_one_sa(conn, stmt)
    if row is None:
        return None
    lines = await get_document_lines(conn, tenant_id, row["id"])
    return DocumentRead.model_validate({**row, "positions": lines})


async def get_document_lines(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
) -> list[DocumentLineRead]:
    stmt = (
        sa.select(document_lines_table)
        .where(
            document_lines_table.c.tenant_id == tenant_id,
            document_lines_table.c.document_id == document_id,
        )
        .order_by(document_lines_table.c.line_no)
    )
    rows = await fetch_all_sa(conn, stmt)
    return [DocumentLineRead.model_validate(r) for r in rows]


async def get_document_by_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
    *,
    include_deleted: bool = False,
) -> DocumentRead | None:
    stmt = sa.select(documents_table).where(
        documents_table.c.tenant_id == tenant_id,
        documents_table.c.id == document_id,
    )
    if not include_deleted:
        stmt = stmt.where(documents_table.c.deleted_at.is_(None))
    row = await fetch_one_sa(conn, stmt)
    if row is None:
        return None
    lines = await get_document_lines(conn, tenant_id, document_id)
    return DocumentRead.model_validate({**row, "positions": lines})


async def list_documents(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    doc_type: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[DocumentRead]:
    stmt = sa.select(documents_table).where(
        documents_table.c.tenant_id == tenant_id,
        documents_table.c.deleted_at.is_(None),
    )
    if doc_type is not None:
        stmt = stmt.where(documents_table.c.doc_type == doc_type)
    stmt = stmt.order_by(documents_table.c.moment.desc(), documents_table.c.id.desc())
    stmt = stmt.limit(limit).offset(offset)
    rows = await fetch_all_sa(conn, stmt)
    return [DocumentRead.model_validate({**r, "positions": []}) for r in rows]


async def insert_document(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: DocumentCreate,
) -> DocumentRead:
    if payload.sync_id is not None:
        existing = await get_document_by_sync_id(conn, tenant_id, payload.doc_type, payload.sync_id)
        if existing is not None:
            return existing

    doc_id = uuid7()
    now = datetime.now(UTC)
    sum_minor = MinorMoney(
        sum(
            calc_line_sum_minor(
                line,
                vat_enabled=payload.vat_enabled,
                vat_included=payload.vat_included,
            )
            for line in payload.positions
        )
    )

    values_dict = {
        "id": doc_id,
        "tenant_id": tenant_id,
        "doc_type": payload.doc_type,
        "doc_number": payload.doc_number,
        "moment": payload.moment or now,
        "applicable": False,  # Posting transitions applicable False -> True via posting service.
        "state_id": payload.state_id,
        "organization_id": payload.organization_id,
        "counterparty_id": payload.counterparty_id,
        "contract_id": payload.contract_id,
        "project_id": payload.project_id,
        "warehouse_id": payload.warehouse_id,
        "target_wh_id": payload.target_wh_id,
        "currency_code": payload.currency_code,
        "currency_rate": payload.currency_rate,
        "vat_enabled": payload.vat_enabled,
        "vat_included": payload.vat_included,
        "sum_minor": sum_minor,
        "overhead_minor": payload.overhead_minor,
        "overhead_dist": payload.overhead_dist,
        "reserve_mode": payload.reserve_mode,
        "sync_id": payload.sync_id,
        "external_code": payload.external_code,
        "attributes_json": Jsonb(payload.attributes_json),
        "owner_id": payload.owner_id,
        "department_id": payload.department_id,
        "shared": payload.shared,
        "revision": 1,
        "created_at": now,
        "updated_at": now,
    }
    if payload.sync_id is not None:
        stmt = (
            pg_insert(documents_table)
            .values(**values_dict)
            .on_conflict_do_nothing(index_elements=["tenant_id", "doc_type", "sync_id"])
            .returning(*documents_table.c)
        )
        doc_row = await fetch_one_sa(conn, stmt)
        if doc_row is None:
            existing = await get_document_by_sync_id(
                conn, tenant_id, payload.doc_type, payload.sync_id
            )
            if existing is not None:
                return existing
            # Soft-deleted record with same sync_id: fetch without deleted_at filter
            raw_row = await fetch_one_sa(
                conn,
                sa.select(documents_table).where(
                    documents_table.c.tenant_id == tenant_id,
                    documents_table.c.doc_type == payload.doc_type,
                    documents_table.c.sync_id == payload.sync_id,
                ),
            )
            assert raw_row is not None
            lines = await get_document_lines(conn, tenant_id, raw_row["id"])
            return DocumentRead.model_validate({**raw_row, "positions": lines})
    else:
        stmt = sa.insert(documents_table).values(**values_dict).returning(*documents_table.c)
        doc_row = await fetch_one_sa(conn, stmt)
        assert doc_row is not None

    lines = await _replace_lines(conn, tenant_id, doc_id, payload.positions)

    for parent_id in payload.linked_parent_doc_ids:
        await link_documents(conn, tenant_id, parent_id, doc_id, link_type="related")

    return DocumentRead.model_validate({**doc_row, "positions": lines})


async def _replace_lines(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
    positions: Sequence[DocumentLineCreate],
) -> list[DocumentLineRead]:
    del_stmt = sa.delete(document_lines_table).where(
        document_lines_table.c.tenant_id == tenant_id,
        document_lines_table.c.document_id == document_id,
    )
    await execute_sa(conn, del_stmt)

    if not positions:
        return []

    values = [
        {
            "id": uuid7(),
            "tenant_id": tenant_id,
            "document_id": document_id,
            "line_no": idx + 1,
            "assortment_id": line.assortment_id,
            "lot_id": line.lot_id,
            "slot_id": line.slot_id,
            "target_slot_id": line.target_slot_id,
            "quantity": line.quantity,
            "reserve_qty": line.reserve_qty,
            "intransit_qty": line.intransit_qty,
            "price_minor": line.price_minor,
            "discount_bps": line.discount_bps,
            "vat_rate": line.vat_rate,
            "allocated_overhead_minor": 0,
            "computed_cost_minor": 0,
            "has_negative_cost": False,
            "tracking_codes": line.tracking_codes,
        }
        for idx, line in enumerate(positions)
    ]
    ins_stmt = sa.insert(document_lines_table).values(values).returning(*document_lines_table.c)
    rows = await fetch_all_sa(conn, ins_stmt)
    return [DocumentLineRead.model_validate(r) for r in rows]


async def update_document_fields(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
    payload: DocumentUpdate,
) -> DocumentRead | None:
    """Update document honoring `model_fields_set`; omitted `positions` keeps existing lines."""
    values: dict[str, Any] = {}
    for field in payload.model_fields_set:
        if field in ("positions", "applicable"):
            continue
        val = getattr(payload, field)
        if field == "attributes_json" and val is not None:
            values[field] = Jsonb(val)
        else:
            values[field] = val

    if (
        payload.positions is not None
        or "vat_enabled" in payload.model_fields_set
        or "vat_included" in payload.model_fields_set
    ):
        existing_doc = await get_document_by_id(conn, tenant_id, document_id)
        eff_vat_enabled = (
            payload.vat_enabled
            if payload.vat_enabled is not None
            else (existing_doc.vat_enabled if existing_doc is not None else False)
        )
        eff_vat_included = (
            payload.vat_included
            if payload.vat_included is not None
            else (existing_doc.vat_included if existing_doc is not None else True)
        )
        if payload.positions is not None:
            lines = await _replace_lines(conn, tenant_id, document_id, payload.positions)
        else:
            lines = await get_document_lines(conn, tenant_id, document_id)
        values["sum_minor"] = sum(
            calc_line_sum_minor(
                line,
                vat_enabled=eff_vat_enabled,
                vat_included=eff_vat_included,
            )
            for line in lines
        )
    else:
        lines = await get_document_lines(conn, tenant_id, document_id)

    if not values:
        return await get_document_by_id(conn, tenant_id, document_id)

    values["updated_at"] = datetime.now(UTC)
    stmt = (
        sa.update(documents_table)
        .where(
            documents_table.c.tenant_id == tenant_id,
            documents_table.c.id == document_id,
            documents_table.c.deleted_at.is_(None),
        )
        .values(**values)
        .returning(*documents_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    if row is None:
        return None
    return DocumentRead.model_validate({**row, "positions": lines})


async def set_document_applicable(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
    *,
    applicable: bool,
    bump_revision: bool = False,
) -> None:
    values: dict[str, Any] = {
        "applicable": applicable,
        "updated_at": datetime.now(UTC),
    }
    if bump_revision:
        values["revision"] = documents_table.c.revision + 1
    stmt = (
        sa.update(documents_table)
        .where(
            documents_table.c.tenant_id == tenant_id,
            documents_table.c.id == document_id,
        )
        .values(**values)
    )
    await execute_sa(conn, stmt)


async def soft_delete_document(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
) -> bool:
    stmt = (
        sa.update(documents_table)
        .where(
            documents_table.c.tenant_id == tenant_id,
            documents_table.c.id == document_id,
            documents_table.c.deleted_at.is_(None),
        )
        .values(deleted_at=datetime.now(UTC), updated_at=datetime.now(UTC))
    )
    return (await execute_sa(conn, stmt)) > 0


async def link_documents(
    conn: AsyncConnection,
    tenant_id: UUID,
    parent_doc_id: UUID,
    child_doc_id: UUID,
    *,
    link_type: str = "related",
) -> None:
    stmt = (
        postgresql.insert(document_links_table)
        .values(
            tenant_id=tenant_id,
            parent_doc_id=parent_doc_id,
            child_doc_id=child_doc_id,
            link_type=link_type,
        )
        .on_conflict_do_nothing()
    )
    await execute_sa(conn, stmt)


async def get_parent_links(
    conn: AsyncConnection,
    tenant_id: UUID,
    child_doc_id: UUID,
) -> list[DocumentLinkRead]:
    stmt = sa.select(document_links_table).where(
        document_links_table.c.tenant_id == tenant_id,
        document_links_table.c.child_doc_id == child_doc_id,
    )
    return [DocumentLinkRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]


async def insert_document_state(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: DocumentStateCreate,
) -> DocumentStateRead:
    stmt = (
        sa.insert(document_states_table)
        .values(
            id=uuid7(),
            tenant_id=tenant_id,
            doc_type=payload.doc_type,
            name=payload.name,
            color=payload.color,
            state_type=payload.state_type,
        )
        .returning(*document_states_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return DocumentStateRead.model_validate(row)


async def list_document_states(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc_type: str | None = None,
) -> list[DocumentStateRead]:
    stmt = sa.select(document_states_table).where(document_states_table.c.tenant_id == tenant_id)
    if doc_type is not None:
        stmt = stmt.where(document_states_table.c.doc_type == doc_type)
    stmt = stmt.order_by(document_states_table.c.id)
    return [DocumentStateRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]
