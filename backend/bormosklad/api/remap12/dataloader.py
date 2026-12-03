"""Batched `expand` DataLoader eliminating N+1 queries (depth <= 3, limit <= 100)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import sqlalchemy as sa

from bormosklad.api.remap12.meta import build_meta, extract_uuid_from_href
from bormosklad.core.db import fetch_all_sa
from bormosklad.core.errors import BormoSkladError
from bormosklad.modules.catalog.tables import (
    assortment_table,
    contracts_table,
    counterparties_table,
    organizations_table,
    projects_table,
    warehouses_table,
)
from bormosklad.modules.docs.tables import document_states_table

if TYPE_CHECKING:
    from psycopg import AsyncConnection

MAX_EXPAND_DEPTH = 3
MAX_EXPAND_LIMIT = 100


def parse_expand_paths(expand_param: str | None, *, limit: int) -> list[list[str]]:
    """Parse `expand=a.b,c` enforcing max depth 3 and silent ignore when `limit > 100`."""
    if not expand_param or limit > MAX_EXPAND_LIMIT:
        return []

    paths: list[list[str]] = []
    for raw_path in expand_param.split(","):
        parts = [p.strip() for p in raw_path.strip().split(".") if p.strip()]
        if not parts:
            continue
        if len(parts) > MAX_EXPAND_DEPTH:
            raise BormoSkladError(
                f"Expand depth {len(parts)} exceeds maximum of {MAX_EXPAND_DEPTH}",
                code=1035,
            )
        paths.append(parts)
    return paths


async def batch_expand_entities(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    base_url: str,
    rows: list[dict[str, Any]],
    expand_param: str | None,
    limit: int,
    permitted: bool = True,
    can_view_cost: bool = True,
) -> list[dict[str, Any]]:
    """Batch-load expanded refs (`agent`, `organization`, `store`, `assortment`) via ANY($1)."""
    paths = parse_expand_paths(expand_param, limit=limit)
    if not paths or not rows:
        return rows

    field_table_map: dict[str, tuple[sa.Table, str]] = {
        "agent": (counterparties_table, "counterparty"),
        "organization": (organizations_table, "organization"),
        "store": (warehouses_table, "store"),
        "targetStore": (warehouses_table, "store"),
        "assortment": (assortment_table, "product"),
        "contract": (contracts_table, "contract"),
        "project": (projects_table, "project"),
        "state": (document_states_table, "state"),
    }

    def _collect_refs(node: dict[str, Any], path: list[str], depth: int = 0) -> None:
        if depth >= len(path):
            return
        seg = path[depth]
        val = node.get(seg)
        if seg == "positions" and isinstance(val, dict):
            pos_rows = cast("dict[str, Any]", val).get("rows")
            if isinstance(pos_rows, list):
                for prow in cast("list[Any]", pos_rows):
                    if isinstance(prow, dict):
                        _collect_refs(cast("dict[str, Any]", prow), path, depth + 1)
            return
        if isinstance(val, dict):
            val_d = cast("dict[str, Any]", val)
            meta = val_d.get("meta")
            if isinstance(meta, dict):
                href = cast("dict[str, Any]", meta).get("href")
                if isinstance(href, str) and seg in field_table_map:
                    ids_by_field.setdefault(seg, set()).add(extract_uuid_from_href(href))
            if depth + 1 < len(path):
                _collect_refs(val_d, path, depth + 1)

    ids_by_field: dict[str, set[UUID]] = {}
    for row in rows:
        for path in paths:
            _collect_refs(row, path)

    loaded: dict[str, dict[UUID, dict[str, Any]]] = {}

    for field, ids in ids_by_field.items():
        if not ids or field not in field_table_map:
            continue
        tbl, entity_type = field_table_map[field]
        if not permitted:
            loaded[field] = {
                eid: {"meta": build_meta(base_url, entity_type, eid, permitted=False)}
                for eid in ids
            }
            continue

        stmt = sa.select(tbl).where(
            tbl.c.tenant_id == tenant_id,
            tbl.c.id == sa.any_(sa.literal(list(ids))),
        )
        fetched = await fetch_all_sa(conn, stmt)

        loaded[field] = {}
        for item in fetched:
            eid = item["id"]
            actual_type = str(item.get("kind", "product")) if field == "assortment" else entity_type
            payload: dict[str, Any] = {
                "meta": build_meta(base_url, actual_type, eid),
                "id": str(eid),
                "name": item.get("name"),
            }
            if "code" in item and item["code"] is not None:
                payload["code"] = item["code"]
            if field == "assortment" and can_view_cost and "buy_price_minor" in item:
                payload["buyPrice"] = {"value": int(item["buy_price_minor"]) // 100}
            loaded[field][eid] = payload

    def _apply_refs(node: dict[str, Any], path: list[str], depth: int = 0) -> None:
        if depth >= len(path):
            return
        seg = path[depth]
        val = node.get(seg)
        if seg == "positions" and isinstance(val, dict):
            pos_rows = cast("dict[str, Any]", val).get("rows")
            if isinstance(pos_rows, list):
                for prow in cast("list[Any]", pos_rows):
                    if isinstance(prow, dict):
                        _apply_refs(cast("dict[str, Any]", prow), path, depth + 1)
            return
        if isinstance(val, dict):
            val_d = cast("dict[str, Any]", val)
            meta = val_d.get("meta")
            if isinstance(meta, dict):
                href = cast("dict[str, Any]", meta).get("href")
                if isinstance(href, str):
                    eid = extract_uuid_from_href(href)
                    if eid in loaded.get(seg, {}):
                        node[seg] = dict(loaded[seg][eid])
            if depth + 1 < len(path):
                sub = node.get(seg)
                if isinstance(sub, dict):
                    _apply_refs(cast("dict[str, Any]", sub), path, depth + 1)

    for row in rows:
        for path in paths:
            _apply_refs(row, path)

    return rows
