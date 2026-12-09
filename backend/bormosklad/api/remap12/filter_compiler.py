"""Rust AST filter compiler (`bormosklad_core.parse_remap_filter` -> SQLAlchemy Core)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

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


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_escape_like = escape_like


def _coerce_value(
    col: sa.Column[Any],
    raw: str,
    entity_type: str,
    field: str,
    *,
    tz_name: str = "UTC",
) -> Any:
    col_type = col.type
    if isinstance(col_type, sa.Boolean):
        return raw.lower() == "true"
    if isinstance(col_type, sa.DateTime):
        # Remap 1.2 format: YYYY-MM-DD HH:MM:SS or ISO-8601
        cleaned = raw.replace(" ", "T")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=ZoneInfo(tz_name)).astimezone(UTC)
        return dt.astimezone(UTC)
    if isinstance(col_type, sa.BigInteger | sa.Integer):
        if entity_type == "document" and field == "sum":
            return int(Decimal(raw) * 100)  # kopeks -> MinorMoney
        return int(raw)
    # UUID reference columns
    if field in ("id", "agent", "organization", "store"):
        if raw.startswith("http"):
            return extract_uuid_from_href(raw)
        try:
            return UUID(raw)
        except ValueError as exc:
            raise BormoSkladError(
                f"Invalid UUID for filter '{field}': {raw}",
                code=1030,
            ) from exc
    return raw


def _compile_attr_predicate(
    eai: Any,
    attr_type: str,
    op: str,
    raw_value: str,
    *,
    tz_name: str = "UTC",
) -> ColumnElement[bool]:
    col_map = {
        "long": eai.c.val_num,
        "double": eai.c.val_num,
        "time": eai.c.val_ts,
        "boolean": eai.c.val_bool,
        "customentity": eai.c.val_ref_id,
    }
    col = col_map.get(attr_type, eai.c.val_text)
    if raw_value == "":
        if op == "=":
            return col.is_(None)
        if op == "!=":
            return col.is_not(None)

    try:
        if attr_type in ("long", "double"):
            val: Any = Decimal(raw_value)
        elif attr_type == "time":
            dt = datetime.fromisoformat(raw_value.replace(" ", "T"))
            val = (
                dt.replace(tzinfo=ZoneInfo(tz_name)).astimezone(UTC)
                if dt.tzinfo is None
                else dt.astimezone(UTC)
            )
        elif attr_type == "boolean":
            val = raw_value.lower() == "true"
        elif attr_type == "customentity":
            val = (
                extract_uuid_from_href(raw_value)
                if raw_value.startswith("http")
                else UUID(raw_value)
            )
        else:
            val = raw_value
    except (ValueError, ArithmeticError) as exc:
        raise BormoSkladError(
            f"Invalid attribute filter value '{raw_value}' for type '{attr_type}'",
            code=1030,
        ) from exc

    if op == "=":
        return col == val
    if op == "!=":
        return col != val
    if op == "<":
        return col < val
    if op == ">":
        return col > val
    if op == "<=":
        return col <= val
    if op == ">=":
        return col >= val
    if op == "~" and attr_type == "string":
        return col.ilike(f"%{_escape_like(raw_value)}%", escape="\\")
    if op == "~=" and attr_type == "string":
        return col.ilike(f"{_escape_like(raw_value)}%", escape="\\")
    if op == "=~" and attr_type == "string":
        return col.ilike(f"%{_escape_like(raw_value)}", escape="\\")
    if op == "!~" and attr_type == "string":
        return ~col.ilike(f"%{_escape_like(raw_value)}%", escape="\\")
    raise BormoSkladError(
        f"Unsupported attribute filter operator '{op}' for '{attr_type}'",
        code=1031,
    )


def compile_remap_filter(
    entity_type: str,
    raw_filter: str | None,
    *,
    tz_name: str = "UTC",
    attr_types: dict[UUID, str] | None = None,
) -> list[ColumnElement[bool]]:
    """Parse Remap 1.2 `filter=...` via Rust AST and compile to SQLAlchemy Core predicates."""
    if not raw_filter:
        return []

    allowlist = ENTITY_ALLOWLISTS.get(entity_type)
    if allowlist is None:
        raise BormoSkladError(f"Unsupported Remap entity for filter: {entity_type}", code=1009)

    clauses = bormosklad_core.parse_remap_filter(raw_filter)
    predicates: list[ColumnElement[bool]] = []
    eq_groups: dict[str, list[Any]] = {}

    for clause in clauses:
        if clause.field.startswith("attr."):
            try:
                attr_uuid = UUID(clause.field.removeprefix("attr."))
            except ValueError as exc:
                raise BormoSkladError(
                    f"Invalid attribute UUID in filter: '{clause.field}'", code=1030
                ) from exc
            tbl_id_col = allowlist["id"]
            tbl_tid_col = tbl_id_col.table.c.tenant_id
            eai = sa.table(
                "entity_attribute_index",
                sa.column("tenant_id"),
                sa.column("entity_type"),
                sa.column("entity_id"),
                sa.column("attribute_id"),
                sa.column("val_text"),
                sa.column("val_num"),
                sa.column("val_ts"),
                sa.column("val_bool"),
                sa.column("val_ref_id"),
            )
            resolved_type = (attr_types or {}).get(attr_uuid, "string")
            attr_pred = _compile_attr_predicate(
                eai, resolved_type, clause.operator, clause.value, tz_name=tz_name
            )
            predicates.append(
                sa.exists(
                    sa.select(sa.literal(1)).where(
                        eai.c.tenant_id == tbl_tid_col,
                        eai.c.entity_type == entity_type,
                        eai.c.entity_id == tbl_id_col,
                        eai.c.attribute_id == attr_uuid,
                        attr_pred,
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
            if clause.operator == "!=":
                want_deleted = not want_deleted
            elif clause.operator != "=":
                raise BormoSkladError(
                    f"Unsupported operator '{clause.operator}' for isDeleted", code=1031
                )
            predicates.append(col.is_not(None) if want_deleted else col.is_(None))
            continue

        op = clause.operator
        if clause.value == "" and op in ("=", "!="):
            predicates.append(col.is_(None) if op == "=" else col.is_not(None))
            continue

        val = _coerce_value(col, clause.value, entity_type, clause.field, tz_name=tz_name)
        if op == "=":
            eq_groups.setdefault(clause.field, []).append(val)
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
            predicates.append(col.ilike(f"%{_escape_like(str(val))}%", escape="\\"))
        elif op == "~=":
            predicates.append(col.ilike(f"{_escape_like(str(val))}%", escape="\\"))
        elif op == "=~":
            predicates.append(col.ilike(f"%{_escape_like(str(val))}", escape="\\"))
        elif op == "!~":
            predicates.append(~col.ilike(f"%{_escape_like(str(val))}%", escape="\\"))
        else:
            raise BormoSkladError(f"Unsupported filter operator: {op}", code=1031)

    for field, vals in eq_groups.items():
        col = allowlist[field]
        if len(vals) == 1:
            predicates.append(col == vals[0])
        else:
            predicates.append(sa.or_(*(col == v for v in vals)))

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
        if not part.strip():
            continue
        pieces = part.strip().split(",")
        field = pieces[0].strip()
        direction = pieces[1].strip().lower() if len(pieces) > 1 else "asc"
        if direction not in ("asc", "desc"):
            raise BormoSkladError(f"Invalid sort direction '{direction}' for '{field}'", code=1032)
        col = allowlist.get(field)
        if col is None:
            raise BormoSkladError(
                f"Order field '{field}' is not allowed for '{entity_type}'",
                code=1032,
            )
        exprs.append(col.desc() if direction == "desc" else col.asc())
    return exprs or [default_col.asc()]
