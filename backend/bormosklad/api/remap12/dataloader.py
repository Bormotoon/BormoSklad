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
    counterparties_table,
    organizations_table,
    warehouses_table,
)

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

    top_fields = {p[0] for p in paths}

    ids_by_field: dict[str, set[UUID]] = {f: set() for f in top_fields}
    for row in rows:
        for field in top_fields:
            ref = row.get(field)
            if isinstance(ref, dict):
                ref_d = cast("dict[str, Any]", ref)
                meta = ref_d.get("meta")
                if isinstance(meta, dict):
                    meta_d = cast("dict[str, Any]", meta)
                    href = meta_d.get("href")
                    if isinstance(href, str):
                        ids_by_field[field].add(extract_uuid_from_href(href))

    loaded: dict[str, dict[UUID, dict[str, Any]]] = {}
    field_table_map: dict[str, tuple[sa.Table, str]] = {
        "agent": (counterparties_table, "counterparty"),
        "organization": (organizations_table, "organization"),
        "store": (warehouses_table, "store"),
        "assortment": (assortment_table, "product"),
    }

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
            payload: dict[str, Any] = {
                "meta": build_meta(base_url, entity_type, eid),
                "id": str(eid),
                "name": item.get("name"),
            }
            if "code" in item and item["code"] is not None:
                payload["code"] = item["code"]
            if entity_type == "product" and can_view_cost and "buy_price_minor" in item:
                payload["buyPrice"] = {"value": int(item["buy_price_minor"]) // 100}
            loaded[field][eid] = payload

    for row in rows:
        for field in top_fields:
            ref = row.get(field)
            if isinstance(ref, dict):
                ref_d = cast("dict[str, Any]", ref)
                meta = ref_d.get("meta")
                if isinstance(meta, dict):
                    meta_d = cast("dict[str, Any]", meta)
                    href = meta_d.get("href")
                    if isinstance(href, str):
                        eid = extract_uuid_from_href(href)
                        if eid in loaded.get(field, {}):
                            row[field] = loaded[field][eid]

    _ = fetch_all_sa
    return rows
