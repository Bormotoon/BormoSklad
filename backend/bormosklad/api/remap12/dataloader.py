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
from bormosklad.modules.iam.rbac import employees_table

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
    scopes: tuple[str, ...] = ("*",),
    allowed_warehouse_ids: list[UUID] | None = None,
) -> list[dict[str, Any]]:
    """Iterative multi-hop DataLoader expanding `a.b.c` via `WHERE id = ANY($1)` per level."""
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
        "owner": (employees_table, "employee"),
    }
    field_scope_map: dict[str, str] = {
        "agent": "catalog:read",
        "organization": "catalog:read",
        "store": "catalog:read",
        "targetStore": "catalog:read",
        "assortment": "catalog:read",
        "contract": "catalog:read",
        "project": "catalog:read",
        "state": "docs:read",
        "owner": "iam:read",
    }

    for level in range(MAX_EXPAND_DEPTH):
        ids_by_field: dict[str, set[UUID]] = {}

        def _collect_at_level(
            node: dict[str, Any],
            path: list[str],
            depth: int = 0,
            *,
            target_level: int = level,
            collected: dict[str, set[UUID]] = ids_by_field,
        ) -> None:
            if depth >= len(path):
                return
            seg = path[depth]
            val = node.get(seg)
            if seg == "positions" and isinstance(val, dict):
                pos_rows = cast("dict[str, Any]", val).get("rows")
                if isinstance(pos_rows, list):
                    for prow in cast("list[Any]", pos_rows):
                        if isinstance(prow, dict):
                            _collect_at_level(
                                cast("dict[str, Any]", prow),
                                path,
                                depth + 1,
                                target_level=target_level,
                                collected=collected,
                            )
                return
            if isinstance(val, dict):
                val_d = cast("dict[str, Any]", val)
                if depth == target_level:
                    meta = val_d.get("meta")
                    if isinstance(meta, dict):
                        href = cast("dict[str, Any]", meta).get("href")
                        if isinstance(href, str) and seg in field_table_map:
                            collected.setdefault(seg, set()).add(extract_uuid_from_href(href))
                elif depth < target_level:
                    _collect_at_level(
                        val_d,
                        path,
                        depth + 1,
                        target_level=target_level,
                        collected=collected,
                    )

        for row in rows:
            for path in paths:
                if len(path) > level:
                    _collect_at_level(row, path)

        if not ids_by_field:
            continue

        loaded: dict[str, dict[UUID, dict[str, Any]]] = {}
        for field, ids in ids_by_field.items():
            if not ids or field not in field_table_map:
                continue
            tbl, entity_type = field_table_map[field]
            req_scope = field_scope_map.get(field, "catalog:read")
            has_field_scope = "*" in scopes or req_scope in scopes
            if not permitted or not has_field_scope:
                loaded[field] = {
                    eid: {"meta": build_meta(base_url, entity_type, eid, permitted=False)}
                    for eid in ids
                }
                continue

            allowed_set: set[UUID] | None = (
                set(allowed_warehouse_ids)
                if allowed_warehouse_ids and field in ("store", "targetStore")
                else None
            )
            query_ids = [eid for eid in ids if allowed_set is None or eid in allowed_set]
            loaded[field] = {
                eid: {"meta": build_meta(base_url, entity_type, eid, permitted=False)}
                for eid in ids
                if allowed_set is not None and eid not in allowed_set
            }
            if not query_ids:
                continue

            if field == "owner":
                stmt = sa.select(
                    employees_table.c.id,
                    employees_table.c.name,
                    employees_table.c.email,
                    employees_table.c.login,
                    employees_table.c.department_id,
                    employees_table.c.archived,
                ).where(
                    employees_table.c.tenant_id == tenant_id,
                    employees_table.c.id == sa.any_(sa.literal(query_ids)),
                )
            else:
                stmt = sa.select(tbl).where(
                    tbl.c.tenant_id == tenant_id,
                    tbl.c.id == sa.any_(sa.literal(query_ids)),
                )
            fetched = await fetch_all_sa(conn, stmt)

            for item in fetched:
                eid = item["id"]
                actual_type = (
                    str(item.get("kind", "product")) if field == "assortment" else entity_type
                )
                payload: dict[str, Any] = {
                    "meta": build_meta(base_url, actual_type, eid),
                    "id": str(eid),
                    "name": item.get("name"),
                }
                if field == "owner":
                    payload["email"] = item.get("email")
                    payload["uid"] = item.get("login")
                    payload["archived"] = bool(item.get("archived", False))
                    if item.get("department_id") is not None:
                        payload["group"] = {
                            "meta": build_meta(base_url, "group", item["department_id"])
                        }
                if "code" in item and item["code"] is not None:
                    payload["code"] = item["code"]
                if field == "assortment" and can_view_cost and "buy_price_minor" in item:
                    payload["buyPrice"] = {"value": int(item["buy_price_minor"]) // 100}
                if field == "contract" and item.get("counterparty_id") is not None:
                    payload["agent"] = {
                        "meta": build_meta(base_url, "counterparty", item["counterparty_id"])
                    }
                loaded[field][eid] = payload

        def _apply_at_level(
            node: dict[str, Any],
            path: list[str],
            depth: int = 0,
            *,
            target_level: int = level,
            loaded_map: dict[str, dict[UUID, dict[str, Any]]] = loaded,
        ) -> None:
            if depth >= len(path):
                return
            seg = path[depth]
            val = node.get(seg)
            if seg == "positions" and isinstance(val, dict):
                pos_rows = cast("dict[str, Any]", val).get("rows")
                if isinstance(pos_rows, list):
                    for prow in cast("list[Any]", pos_rows):
                        if isinstance(prow, dict):
                            _apply_at_level(
                                cast("dict[str, Any]", prow),
                                path,
                                depth + 1,
                                target_level=target_level,
                                loaded_map=loaded_map,
                            )
                return
            if isinstance(val, dict):
                val_d = cast("dict[str, Any]", val)
                if depth == target_level:
                    meta = val_d.get("meta")
                    if isinstance(meta, dict):
                        href = cast("dict[str, Any]", meta).get("href")
                        if isinstance(href, str):
                            eid = extract_uuid_from_href(href)
                            if eid in loaded_map.get(seg, {}):
                                node[seg] = dict(loaded_map[seg][eid])
                elif depth < target_level:
                    _apply_at_level(
                        val_d,
                        path,
                        depth + 1,
                        target_level=target_level,
                        loaded_map=loaded_map,
                    )

        for row in rows:
            for path in paths:
                if len(path) > level:
                    _apply_at_level(row, path)

    return rows
