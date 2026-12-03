"""Rust AST filter compiler (`bormosklad_core.parse_remap_filter` -> SQLAlchemy Core)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import bormosklad_core
import sqlalchemy as sa
from sqlalchemy.sql.elements import ColumnElement

from bormosklad.api.remap12.meta import extract_uuid_from_href
from bormosklad.core.errors import BormoSkladError
from bormosklad.modules.catalog.tables import (
    assortment_table,
    counterparties_table,
    organizations_table,
    warehouses_table,
)
from bormosklad.modules.docs.tables import documents_table

ENTITY_ALLOWLISTS: dict[str, dict[str, sa.Column[Any]]] = {
    "product": {
        "id": assortment_table.c.id,
        "name": assortment_table.c.name,
        "code": assortment_table.c.code,
        "article": assortment_table.c.article,
        "externalCode": assortment_table.c.external_code,
        "archived": assortment_table.c.archived,
        "updated": assortment_table.c.updated_at,
    },
    "assortment": {
        "id": assortment_table.c.id,
        "name": assortment_table.c.name,
        "code": assortment_table.c.code,
        "article": assortment_table.c.article,
        "externalCode": assortment_table.c.external_code,
        "archived": assortment_table.c.archived,
        "updated": assortment_table.c.updated_at,
    },
    "counterparty": {
        "id": counterparties_table.c.id,
        "name": counterparties_table.c.name,
        "inn": counterparties_table.c.inn,
        "code": counterparties_table.c.code,
        "externalCode": counterparties_table.c.external_code,
        "archived": counterparties_table.c.archived,
        "updated": counterparties_table.c.updated_at,
    },
    "organization": {
        "id": organizations_table.c.id,
        "name": organizations_table.c.name,
        "inn": organizations_table.c.inn,
        "code": organizations_table.c.code,
        "archived": organizations_table.c.archived,
    },
    "store": {
        "id": warehouses_table.c.id,
        "name": warehouses_table.c.name,
        "code": warehouses_table.c.code,
        "archived": warehouses_table.c.archived,
    },
    "document": {
        "id": documents_table.c.id,
        "name": documents_table.c.doc_number,
        "moment": documents_table.c.moment,
        "applicable": documents_table.c.applicable,
        "sum": documents_table.c.sum_minor,
        "externalCode": documents_table.c.external_code,
        "updated": documents_table.c.updated_at,
        "agent": documents_table.c.counterparty_id,
        "organization": documents_table.c.organization_id,
        "store": documents_table.c.warehouse_id,
        "isDeleted": documents_table.c.deleted_at,
    },
}


def _coerce_value(col: sa.Column[Any], raw: str, entity_type: str, field: str) -> Any:
    col_type = col.type
    if isinstance(col_type, sa.Boolean):
        return raw.lower() == "true"
    if isinstance(col_type, sa.DateTime):
        # Remap 1.2 format: YYYY-MM-DD HH:MM:SS or ISO-8601
        cleaned = raw.replace(" ", "T")
        dt = datetime.fromisoformat(cleaned)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    if isinstance(col_type, sa.BigInteger | sa.Integer):
        if entity_type == "document" and field == "sum":
            return int(Decimal(raw) * 100)  # kopeks -> MinorMoney
        return int(raw)
    # UUID reference columns
    if field in ("id", "agent", "organization", "store"):
        if raw.startswith("http"):
            return extract_uuid_from_href(raw)
        return UUID(raw)
    return raw


def compile_remap_filter(
    entity_type: str,
    raw_filter: str | None,
) -> list[ColumnElement[bool]]:
    """Parse Remap 1.2 `filter=...` via Rust AST and compile to SQLAlchemy Core predicates."""
    if not raw_filter:
        return []

    allowlist = ENTITY_ALLOWLISTS.get(entity_type)
    if allowlist is None:
        raise BormoSkladError(f"Unsupported Remap entity for filter: {entity_type}", code=1009)

    clauses = bormosklad_core.parse_remap_filter(raw_filter)
    predicates: list[ColumnElement[bool]] = []

    for clause in clauses:
        if clause.field.startswith("attr."):
            attr_uuid = UUID(clause.field.removeprefix("attr."))
            tbl_id_col = allowlist["id"]
            tbl_tid_col = (
                assortment_table.c.tenant_id
                if entity_type in ("product", "assortment")
                else counterparties_table.c.tenant_id
                if entity_type == "counterparty"
                else documents_table.c.tenant_id
            )
            eai = sa.table(
                "entity_attribute_index",
                sa.column("tenant_id"),
                sa.column("entity_type"),
                sa.column("entity_id"),
                sa.column("attribute_id"),
                sa.column("val_text"),
            )
            predicates.append(
                sa.exists(
                    sa.select(sa.literal(1)).where(
                        eai.c.tenant_id == tbl_tid_col,
                        eai.c.entity_type == entity_type,
                        eai.c.entity_id == tbl_id_col,
                        eai.c.attribute_id == attr_uuid,
                        eai.c.val_text == clause.value,
                    )
                )
            )
            continue

        col = allowlist.get(clause.field)
        if col is None:
            raise BormoSkladError(
                f"Filter field '{clause.field}' is not allowed for '{entity_type}'",
                code=1030,
            )

        if clause.field == "isDeleted":
            want_deleted = clause.value.lower() == "true"
            predicates.append(col.is_not(None) if want_deleted else col.is_(None))
            continue

        val = _coerce_value(col, clause.value, entity_type, clause.field)
        op = clause.operator
        if op == "=":
            predicates.append(col == val)
        elif op == "!=":
            predicates.append(col != val)
        elif op == "<":
            predicates.append(col < val)
        elif op == ">":
            predicates.append(col > val)
        elif op == "<=":
            predicates.append(col <= val)
        elif op == ">=":
            predicates.append(col >= val)
        elif op == "~":
            predicates.append(col.ilike(f"{val}%"))
        elif op == "~=":
            predicates.append(col.ilike(f"%{val}%"))
        elif op == "=~":
            predicates.append(col.ilike(f"%{val}"))
        elif op == "!~":
            predicates.append(~col.ilike(f"%{val}%"))
        else:
            raise BormoSkladError(f"Unsupported filter operator: {op}", code=1031)

    return predicates


def compile_remap_order(
    entity_type: str,
    order_param: str | None,
    default_col: sa.Column[Any],
) -> list[sa.UnaryExpression[Any]]:
    """Compile `order=field,asc|desc` against the entity allowlist."""
    if not order_param:
        return [default_col.asc()]

    allowlist = ENTITY_ALLOWLISTS.get(entity_type, {})
    exprs: list[sa.UnaryExpression[Any]] = []
    for part in order_param.split(";"):
        pieces = part.strip().split(",")
        field = pieces[0].strip()
        direction = pieces[1].strip().lower() if len(pieces) > 1 else "asc"
        col = allowlist.get(field)
        if col is None:
            raise BormoSkladError(
                f"Order field '{field}' is not allowed for '{entity_type}'",
                code=1032,
            )
        exprs.append(col.desc() if direction == "desc" else col.asc())
    return exprs or [default_col.asc()]
