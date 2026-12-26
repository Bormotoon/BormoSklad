"""Modular Remap 1.2 handlers for extended entities (F7 / T5.2).

Covers:
  - productfolder, pricetype, contract, project, employee (no password_hash!),
    group (departments), customentity, paymentin, paymentout, cashin, cashout,
    retailstore, retailshift, processingplan, processing
  - /entity/bundle/{bundle_id}/components (GET, POST)
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, LiteralString, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from bormosklad.api.auth import AuthContext
from bormosklad.api.remap12.meta import build_meta, build_meta_array, extract_uuid_from_href
from bormosklad.api.remap12.serializers import (
    format_remap_dt,
    kopeks_to_minor,
    mask_cost_fields,
    minor_to_kopeks,
    remap_json_response,
)
from bormosklad.api.v2.deps import has_scope
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError, PermissionDeniedError
from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7


def remap_error_response(
    status_code: int,
    message: str,
    *,
    code: int = 1001,
    headers: dict[str, str] | None = None,
) -> Response:
    return remap_json_response(
        {"errors": [{"error": message, "code": code}]},
        status_code=status_code,
        headers=headers,
    )


extended_router = APIRouter(tags=["remap1.2-extended"])

EXTENDED_SIMPLE_ENTITIES: dict[str, dict[str, Any]] = {
    "productfolder": {
        "table": "product_folders",
        "read_scope": "catalog:read",
        "write_scope": "catalog:write",
        "cols": ("id", "name", "code", "external_code", "parent_id", "archived"),
        "search_cols": ("name", "code"),
    },
    "pricetype": {
        "table": "price_types",
        "read_scope": "catalog:read",
        "write_scope": "catalog:write",
        "cols": ("id", "name", "external_code"),
        "search_cols": ("name",),
    },
    "contract": {
        "table": "contracts",
        "read_scope": "catalog:read",
        "write_scope": "catalog:write",
        "cols": (
            "id",
            "name",
            "code",
            "contract_type",
            "organization_id",
            "counterparty_id",
            "moment",
            "sum_minor",
            "archived",
        ),
        "search_cols": ("name", "code"),
    },
    "project": {
        "table": "projects",
        "read_scope": "catalog:read",
        "write_scope": "catalog:write",
        "cols": ("id", "name", "code", "description", "archived"),
        "search_cols": ("name", "code"),
    },
    "employee": {
        "table": "employees",
        "read_scope": "iam:read",
        "write_scope": "iam:write",
        # Explicitly exclude password_hash from every SELECT/response!
        "cols": ("id", "name", "email", "login", "department_id", "archived"),
        "search_cols": ("name", "email", "login"),
    },
    "group": {
        "table": "departments",
        "read_scope": "iam:read",
        "write_scope": "iam:write",
        "cols": ("id", "name"),
        "search_cols": ("name",),
    },
    "customentity": {
        "table": "custom_entities",
        "read_scope": "catalog:read",
        "write_scope": "catalog:write",
        "cols": ("id", "entity_type_id", "name", "code", "external_code", "archived"),
        "search_cols": ("name", "code"),
    },
    "retailstore": {
        "table": "retail_stores",
        "read_scope": "retail:read",
        "write_scope": "retail:write",
        "cols": (
            "id",
            "name",
            "warehouse_id",
            "organization_id",
            "allow_negative_stock",
            "archived",
        ),
        "search_cols": ("name",),
    },
    "retailshift": {
        "table": "retail_shifts",
        "read_scope": "retail:read",
        "write_scope": "retail:write",
        "cols": (
            "id",
            "retail_store_id",
            "cashier_id",
            "opened_at",
            "closed_at",
            "opening_cash_minor",
            "closing_cash_minor",
            "status",
        ),
        "search_cols": (),
    },
    "processingplan": {
        "table": "processing_plans",
        "read_scope": "mrp:read",
        "write_scope": "mrp:write",
        "cols": (
            "id",
            "name",
            "code",
            "materials_json",
            "products_json",
            "processing_overhead_minor",
            "archived",
        ),
        "search_cols": ("name", "code"),
    },
}

FINANCE_ENTITY_TYPES: dict[str, int] = {
    "paymentin": 1,
    "cashin": 1,
    "paymentout": -1,
    "cashout": -1,
}


def _meta_ref(base_url: str, entity_type: str, entity_id: UUID | str) -> dict[str, Any]:
    return {"meta": build_meta(base_url, entity_type, UUID(str(entity_id)))}


def _extract_id(body: dict[str, Any], key: str) -> UUID | None:
    raw: Any = body.get(key)
    if raw is None:
        return None
    if isinstance(raw, dict):
        raw_d = cast("dict[str, Any]", raw)
        meta: Any = raw_d.get("meta")
        if isinstance(meta, dict):
            meta_d = cast("dict[str, Any]", meta)
            href: Any = meta_d.get("href")
            if isinstance(href, str):
                return extract_uuid_from_href(href)
        rid: Any = raw_d.get("id")
        if isinstance(rid, str):
            return UUID(rid)
        return None
    if isinstance(raw, str):
        return UUID(raw)
    return None


def _serialize_simple_row(entity_type: str, row: dict[str, Any], base_url: str) -> dict[str, Any]:
    eid = UUID(str(row["id"]))
    out: dict[str, Any] = {
        "meta": build_meta(base_url, entity_type, eid),
        "id": str(eid),
    }
    if "name" in row:
        out["name"] = row["name"]
    if "code" in row and row["code"] is not None:
        out["code"] = row["code"]
    if "external_code" in row and row["external_code"] is not None:
        out["externalCode"] = row["external_code"]
    if "description" in row and row["description"] is not None:
        out["description"] = row["description"]
    if "archived" in row:
        out["archived"] = bool(row["archived"])
    if entity_type == "productfolder" and row.get("parent_id"):
        out["productFolder"] = _meta_ref(base_url, "productfolder", row["parent_id"])
    elif entity_type == "contract":
        out["contractType"] = row.get("contract_type", "Sales")
        out["sum"] = minor_to_kopeks(int(row.get("sum_minor") or 0))
        if row.get("moment") is not None:
            out["moment"] = format_remap_dt(row["moment"])
        if row.get("organization_id"):
            out["ownAgent"] = _meta_ref(base_url, "organization", row["organization_id"])
        if row.get("counterparty_id"):
            out["agent"] = _meta_ref(base_url, "counterparty", row["counterparty_id"])
    elif entity_type == "employee":
        out["email"] = row.get("email")
        out["uid"] = row.get("login")
        if row.get("department_id"):
            out["group"] = _meta_ref(base_url, "group", row["department_id"])
    elif entity_type == "customentity":
        out["entityTypeId"] = str(row["entity_type_id"])
    elif entity_type == "retailstore":
        out["allowNegativeStock"] = bool(row.get("allow_negative_stock", True))
        if row.get("warehouse_id"):
            out["store"] = _meta_ref(base_url, "store", row["warehouse_id"])
        if row.get("organization_id"):
            out["organization"] = _meta_ref(base_url, "organization", row["organization_id"])
    elif entity_type == "retailshift":
        out["status"] = row.get("status")
        if row.get("retail_store_id"):
            out["retailStore"] = _meta_ref(base_url, "retailstore", row["retail_store_id"])
        if row.get("opened_at") is not None:
            out["openMoment"] = format_remap_dt(row["opened_at"])
        if row.get("closed_at") is not None:
            out["closeMoment"] = format_remap_dt(row["closed_at"])
        out["openingCash"] = minor_to_kopeks(int(row.get("opening_cash_minor") or 0))
        if row.get("closing_cash_minor") is not None:
            out["closingCash"] = minor_to_kopeks(int(row["closing_cash_minor"]))
    elif entity_type == "processingplan":
        out["materials"] = row.get("materials_json") or []
        out["products"] = row.get("products_json") or []
        out["cost"] = minor_to_kopeks(int(row.get("processing_overhead_minor") or 0))
    return out


def _serialize_finance_row(entity_type: str, row: dict[str, Any], base_url: str) -> dict[str, Any]:
    eid = UUID(str(row["id"]))
    out: dict[str, Any] = {
        "meta": build_meta(base_url, entity_type, eid),
        "id": str(eid),
        "name": row.get("doc_number") or "",
        "moment": format_remap_dt(row["moment"]) if row.get("moment") else None,
        "applicable": bool(row.get("applicable", True)),
        "sum": minor_to_kopeks(int(row.get("amount_minor") or 0)),
        "paymentPurpose": row.get("purpose") or "",
    }
    if row.get("organization_id"):
        out["organization"] = _meta_ref(base_url, "organization", row["organization_id"])
    if row.get("counterparty_id"):
        out["agent"] = _meta_ref(base_url, "counterparty", row["counterparty_id"])
    if row.get("contract_id"):
        out["contract"] = _meta_ref(base_url, "contract", row["contract_id"])
    return out


def _get_auth_dep():
    from bormosklad.api.remap12.router import get_remap_auth

    return get_remap_auth


async def _rate_limit(request: Request, auth: AuthContext) -> dict[str, str]:
    from bormosklad.api.remap12.router import check_rate_limit_db

    return await check_rate_limit_db(request, auth)


def _base_url(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def _require_scope(auth: AuthContext, scope: str) -> None:
    if not has_scope(auth, scope):
        raise PermissionDeniedError(f"Missing required scope: {scope}")


async def _handle_simple_list(
    entity_type: str,
    request: Request,
    auth: AuthContext,
    search: str | None,
    limit: int,
    offset: int,
) -> Response:
    spec = EXTENDED_SIMPLE_ENTITIES[entity_type]
    _require_scope(auth, spec["read_scope"])
    rl_headers = await _rate_limit(request, auth)
    pool = request.app.state.db_pool
    cols_sql = ", ".join(spec["cols"])
    table = spec["table"]
    where_parts = ["tenant_id = %s"]
    params: list[Any] = [auth.tenant_id]
    if search and spec["search_cols"]:
        like_pat = f"%{search}%"
        ors = [f"{col} ILIKE %s" for col in spec["search_cols"]]
        where_parts.append(f"({' OR '.join(ors)})")
        params.extend([like_pat] * len(ors))
    where_sql = " AND ".join(where_parts)
    async with tenant_tx(pool, auth.tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            cast("LiteralString", f"SELECT count(*) AS cnt FROM {table} WHERE {where_sql}"),  # noqa: S608
            tuple(params),
        )
        cnt_row = await cur.fetchone()
        total = int(cnt_row["cnt"]) if cnt_row else 0
        await cur.execute(
            cast(
                "LiteralString",
                f"SELECT {cols_sql} FROM {table} WHERE {where_sql} "  # noqa: S608
                "ORDER BY id DESC LIMIT %s OFFSET %s",
            ),
            (*params, limit, offset),
        )
        rows = await cur.fetchall()
    base = _base_url(request)
    out = [
        mask_cost_fields(
            _serialize_simple_row(entity_type, r, base), can_view_cost=auth.can_view_cost
        )
        for r in rows
    ]
    return remap_json_response(
        {
            "meta": build_meta_array(base, entity_type, size=total, limit=limit, offset=offset),
            "rows": out,
        },
        headers=rl_headers,
    )


async def _handle_simple_get(
    entity_type: str,
    entity_id: UUID,
    request: Request,
    auth: AuthContext,
) -> Response:
    spec = EXTENDED_SIMPLE_ENTITIES[entity_type]
    _require_scope(auth, spec["read_scope"])
    rl_headers = await _rate_limit(request, auth)
    pool = request.app.state.db_pool
    cols_sql = ", ".join(spec["cols"])
    table = spec["table"]
    async with tenant_tx(pool, auth.tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            cast(
                "LiteralString",
                f"SELECT {cols_sql} FROM {table} WHERE tenant_id = %s AND id = %s",  # noqa: S608
            ),
            (auth.tenant_id, entity_id),
        )
        row = await cur.fetchone()
    if row is None:
        return remap_error_response(
            status.HTTP_404_NOT_FOUND, f"{entity_type} not found", code=1021, headers=rl_headers
        )
    return remap_json_response(
        mask_cost_fields(
            _serialize_simple_row(entity_type, row, _base_url(request)),
            can_view_cost=auth.can_view_cost,
        ),
        headers=rl_headers,
    )


async def _handle_simple_create(
    entity_type: str,
    request: Request,
    auth: AuthContext,
) -> Response:
    spec = EXTENDED_SIMPLE_ENTITIES[entity_type]
    _require_scope(auth, spec["write_scope"])
    rl_headers = await _rate_limit(request, auth)
    raw_body: Any = await request.json()
    is_bulk = isinstance(raw_body, list)
    bodies: list[dict[str, Any]] = (
        cast("list[dict[str, Any]]", raw_body) if is_bulk else [cast("dict[str, Any]", raw_body)]
    )
    pool = request.app.state.db_pool
    cols_sql = ", ".join(spec["cols"])
    table = spec["table"]
    base = _base_url(request)

    def _build_data(body: dict[str, Any]) -> dict[str, Any]:
        new_id = uuid7()
        data: dict[str, Any] = {"id": new_id, "tenant_id": auth.tenant_id}
        if entity_type == "productfolder":
            data["name"] = str(body.get("name") or "")
            data["code"] = body.get("code")
            data["external_code"] = body.get("externalCode")
            data["parent_id"] = _extract_id(body, "productFolder")
        elif entity_type == "pricetype":
            data["name"] = str(body.get("name") or "")
            data["external_code"] = body.get("externalCode")
        elif entity_type == "contract":
            data["name"] = str(body.get("name") or "")
            data["code"] = body.get("code")
            data["contract_type"] = str(body.get("contractType") or "Sales")
            data["organization_id"] = _extract_id(body, "ownAgent") or _extract_id(
                body, "organization"
            )
            data["counterparty_id"] = _extract_id(body, "agent")
            data["sum_minor"] = int(kopeks_to_minor(int(body.get("sum") or 0)))
            if data["organization_id"] is None or data["counterparty_id"] is None:
                raise BormoSkladError("contract requires ownAgent and agent", code=1005)
        elif entity_type == "project":
            data["name"] = str(body.get("name") or "")
            data["code"] = body.get("code")
            data["description"] = body.get("description")
        elif entity_type == "employee":
            data["name"] = str(body.get("name") or body.get("firstName") or "")
            data["email"] = body.get("email")
            data["login"] = body.get("uid") or body.get("login")
            data["department_id"] = _extract_id(body, "group")
        elif entity_type == "group":
            data["name"] = str(body.get("name") or "")
        elif entity_type == "customentity":
            data["name"] = str(body.get("name") or "")
            data["code"] = body.get("code")
            data["external_code"] = body.get("externalCode")
            raw_et = body.get("entityTypeId")
            data["entity_type_id"] = UUID(str(raw_et)) if raw_et else uuid7()
        elif entity_type == "retailstore":
            data["name"] = str(body.get("name") or "")
            data["warehouse_id"] = _extract_id(body, "store")
            data["organization_id"] = _extract_id(body, "organization")
            data["allow_negative_stock"] = bool(body.get("allowNegativeStock", True))
            if data["warehouse_id"] is None or data["organization_id"] is None:
                raise BormoSkladError("retailstore requires store and organization", code=1005)
        elif entity_type == "retailshift":
            data["retail_store_id"] = _extract_id(body, "retailStore")
            if data["retail_store_id"] is None:
                raise BormoSkladError("retailshift requires retailStore", code=1005)
            data["opening_cash_minor"] = int(kopeks_to_minor(int(body.get("openingCash") or 0)))
            data["status"] = str(body.get("status") or "OPEN")
        elif entity_type == "processingplan":
            data["name"] = str(body.get("name") or "")
            data["code"] = body.get("code")
            data["materials_json"] = Jsonb(body.get("materials") or [])
            data["products_json"] = Jsonb(body.get("products") or [])
            data["processing_overhead_minor"] = int(kopeks_to_minor(int(body.get("cost") or 0)))
        return data

    results: list[dict[str, Any]] = []
    async with tenant_tx(pool, auth.tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        for body in bodies:
            data = _build_data(body)
            keys = list(data.keys())
            placeholders = ", ".join(["%s"] * len(keys))
            await cur.execute(
                cast(
                    "LiteralString",
                    f"INSERT INTO {table} ({', '.join(keys)}) "  # noqa: S608
                    f"VALUES ({placeholders}) RETURNING {cols_sql}",
                ),
                tuple(data[k] for k in keys),
            )
            row = await cur.fetchone()
            assert row is not None
            results.append(
                mask_cost_fields(
                    _serialize_simple_row(entity_type, row, base),
                    can_view_cost=auth.can_view_cost,
                )
            )
    return remap_json_response(
        results if is_bulk else results[0],
        status_code=status.HTTP_200_OK,
        headers=rl_headers,
    )


async def _handle_simple_update(
    entity_type: str,
    entity_id: UUID,
    request: Request,
    auth: AuthContext,
) -> Response:
    spec = EXTENDED_SIMPLE_ENTITIES[entity_type]
    _require_scope(auth, spec["write_scope"])
    rl_headers = await _rate_limit(request, auth)
    body: dict[str, Any] = await request.json()
    pool = request.app.state.db_pool
    cols_sql = ", ".join(spec["cols"])
    table = spec["table"]

    updates: dict[str, Any] = {}
    if "name" in body and "name" in spec["cols"]:
        updates["name"] = body["name"]
    if "code" in body and "code" in spec["cols"]:
        updates["code"] = body["code"]
    if "externalCode" in body and "external_code" in spec["cols"]:
        updates["external_code"] = body["externalCode"]
    if "description" in body and "description" in spec["cols"]:
        updates["description"] = body["description"]
    if "archived" in body and "archived" in spec["cols"]:
        updates["archived"] = bool(body["archived"])
    if entity_type == "employee":
        if "email" in body:
            updates["email"] = body["email"]
        if "uid" in body:
            updates["login"] = body["uid"]
        if "group" in body:
            updates["department_id"] = _extract_id(body, "group")
    elif entity_type == "retailshift":
        if "status" in body:
            updates["status"] = str(body["status"])
        if "closingCash" in body:
            updates["closing_cash_minor"] = (
                int(kopeks_to_minor(int(body["closingCash"])))
                if body["closingCash"] is not None
                else None
            )
            updates["closed_at"] = datetime.now(UTC)
    elif entity_type == "processingplan":
        if "materials" in body:
            updates["materials_json"] = Jsonb(body["materials"] or [])
        if "products" in body:
            updates["products_json"] = Jsonb(body["products"] or [])
        if "cost" in body:
            updates["processing_overhead_minor"] = int(kopeks_to_minor(int(body["cost"] or 0)))

    async with tenant_tx(pool, auth.tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        if updates:
            set_sql = ", ".join(f"{k} = %s" for k in updates)
            await cur.execute(
                cast(
                    "LiteralString",
                    f"UPDATE {table} SET {set_sql} "  # noqa: S608
                    f"WHERE tenant_id = %s AND id = %s RETURNING {cols_sql}",
                ),
                (*updates.values(), auth.tenant_id, entity_id),
            )
        else:
            await cur.execute(
                cast(
                    "LiteralString",
                    f"SELECT {cols_sql} FROM {table} WHERE tenant_id = %s AND id = %s",  # noqa: S608
                ),
                (auth.tenant_id, entity_id),
            )
        row = await cur.fetchone()
    if row is None:
        return remap_error_response(
            status.HTTP_404_NOT_FOUND, f"{entity_type} not found", code=1021, headers=rl_headers
        )
    return remap_json_response(
        mask_cost_fields(
            _serialize_simple_row(entity_type, row, _base_url(request)),
            can_view_cost=auth.can_view_cost,
        ),
        headers=rl_headers,
    )


def _register_simple_entity(entity_type: str) -> None:
    @extended_router.get(f"/entity/{entity_type}")
    async def _list(
        request: Request,
        auth: Annotated[AuthContext, Depends(_get_auth_dep())],
        search: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
        _et: str = entity_type,
    ) -> Response:
        return await _handle_simple_list(_et, request, auth, search, limit, offset)

    @extended_router.get(f"/entity/{entity_type}/{{entity_id}}")
    async def _get(
        entity_id: UUID,
        request: Request,
        auth: Annotated[AuthContext, Depends(_get_auth_dep())],
        _et: str = entity_type,
    ) -> Response:
        return await _handle_simple_get(_et, entity_id, request, auth)

    @extended_router.post(f"/entity/{entity_type}")
    async def _create(
        request: Request,
        auth: Annotated[AuthContext, Depends(_get_auth_dep())],
        _et: str = entity_type,
    ) -> Response:
        return await _handle_simple_create(_et, request, auth)

    @extended_router.put(f"/entity/{entity_type}/{{entity_id}}")
    async def _update(
        entity_id: UUID,
        request: Request,
        auth: Annotated[AuthContext, Depends(_get_auth_dep())],
        _et: str = entity_type,
    ) -> Response:
        return await _handle_simple_update(_et, entity_id, request, auth)


for _simple_et in EXTENDED_SIMPLE_ENTITIES:
    _register_simple_entity(_simple_et)


def _register_finance_entity(entity_type: str, direction: int) -> None:
    @extended_router.get(f"/entity/{entity_type}")
    async def _fin_list(
        request: Request,
        auth: Annotated[AuthContext, Depends(_get_auth_dep())],
        search: Annotated[str | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
        _et: str = entity_type,
    ) -> Response:
        _require_scope(auth, "finance:read")
        rl_headers = await _rate_limit(request, auth)
        pool = request.app.state.db_pool
        where_parts = ["tenant_id = %s", "doc_type = %s", "is_active = TRUE"]
        params: list[Any] = [auth.tenant_id, _et]
        if search:
            where_parts.append("(doc_number ILIKE %s OR purpose ILIKE %s)")
            params.extend([f"%{search}%", f"%{search}%"])
        where_sql = " AND ".join(where_parts)
        async with (
            tenant_tx(pool, auth.tenant_id) as conn,
            conn.cursor(row_factory=dict_row) as cur,
        ):
            await cur.execute(
                cast(
                    "LiteralString",
                    f"SELECT count(*) AS cnt FROM finance_ledger WHERE {where_sql}",  # noqa: S608
                ),
                tuple(params),
            )
            cnt_row = await cur.fetchone()
            total = int(cnt_row["cnt"]) if cnt_row else 0
            await cur.execute(
                cast(
                    "LiteralString",
                    f"SELECT * FROM finance_ledger WHERE {where_sql} "  # noqa: S608
                    "ORDER BY moment DESC LIMIT %s OFFSET %s",
                ),
                (*params, limit, offset),
            )
            rows = await cur.fetchall()
        base = _base_url(request)
        return remap_json_response(
            {
                "meta": build_meta_array(base, _et, size=total, limit=limit, offset=offset),
                "rows": [_serialize_finance_row(_et, r, base) for r in rows],
            },
            headers=rl_headers,
        )

    @extended_router.get(f"/entity/{entity_type}/{{entity_id}}")
    async def _fin_get(
        entity_id: UUID,
        request: Request,
        auth: Annotated[AuthContext, Depends(_get_auth_dep())],
        _et: str = entity_type,
    ) -> Response:
        _require_scope(auth, "finance:read")
        rl_headers = await _rate_limit(request, auth)
        pool = request.app.state.db_pool
        async with (
            tenant_tx(pool, auth.tenant_id) as conn,
            conn.cursor(row_factory=dict_row) as cur,
        ):
            await cur.execute(
                "SELECT * FROM finance_ledger "
                "WHERE tenant_id = %s AND id = %s AND doc_type = %s AND is_active = TRUE",
                (auth.tenant_id, entity_id, _et),
            )
            row = await cur.fetchone()
        if row is None:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND, f"{_et} not found", code=1021, headers=rl_headers
            )
        return remap_json_response(
            _serialize_finance_row(_et, row, _base_url(request)),
            headers=rl_headers,
        )

    @extended_router.post(f"/entity/{entity_type}")
    async def _fin_create(
        request: Request,
        auth: Annotated[AuthContext, Depends(_get_auth_dep())],
        _et: str = entity_type,
        _dir: int = direction,
    ) -> Response:
        from typing import cast

        from bormosklad.modules.finance.schemas import PaymentCreate, PaymentDocType
        from bormosklad.modules.finance.service import create_payment

        _require_scope(auth, "finance:write")
        rl_headers = await _rate_limit(request, auth)
        raw_body: Any = await request.json()
        is_bulk = isinstance(raw_body, list)
        bodies: list[dict[str, Any]] = (
            cast("list[dict[str, Any]]", raw_body)
            if is_bulk
            else [cast("dict[str, Any]", raw_body)]
        )
        pool = request.app.state.db_pool
        base = _base_url(request)
        results: list[dict[str, Any]] = []
        for body in bodies:
            org_id = _extract_id(body, "organization")
            if org_id is None:
                raise BormoSkladError(f"{_et} requires organization", code=1005)
            raw_mom = body.get("moment")
            moment: datetime | None = None
            if raw_mom:
                moment = datetime.fromisoformat(str(raw_mom).replace(" ", "T"))
                if moment.tzinfo is None:
                    moment = moment.replace(tzinfo=UTC)
            raw_sync = body.get("syncId")
            sync_id = UUID(str(raw_sync)) if raw_sync else None
            created = await create_payment(
                pool,
                auth.tenant_id,
                PaymentCreate(
                    doc_type=cast("PaymentDocType", _et),
                    doc_number=str(body.get("name") or f"{_et.upper()}-1"),
                    moment=moment,
                    applicable=bool(body.get("applicable", True)),
                    organization_id=org_id,
                    counterparty_id=_extract_id(body, "agent"),
                    contract_id=_extract_id(body, "contract"),
                    amount_minor=MinorMoney(int(kopeks_to_minor(int(body.get("sum") or 0)))),
                    purpose=str(body.get("paymentPurpose") or "") or None,
                    sync_id=sync_id,
                ),
            )
            results.append(_serialize_finance_row(_et, created.model_dump(), base))
        return remap_json_response(
            results if is_bulk else results[0],
            headers=rl_headers,
        )

    @extended_router.put(f"/entity/{entity_type}/{{entity_id}}")
    async def _fin_update(
        entity_id: UUID,
        request: Request,
        auth: Annotated[AuthContext, Depends(_get_auth_dep())],
        _et: str = entity_type,
    ) -> Response:
        _require_scope(auth, "finance:write")
        rl_headers = await _rate_limit(request, auth)
        body: dict[str, Any] = await request.json()
        pool = request.app.state.db_pool
        async with tenant_tx(pool, auth.tenant_id) as conn:
            cur_chk = await conn.execute(
                "SELECT doc_type FROM finance_ledger "
                "WHERE tenant_id = %s AND id = %s AND is_active = TRUE",
                (auth.tenant_id, entity_id),
            )
            chk_row = await cur_chk.fetchone()
        if chk_row is None or str(chk_row[0]) != _et:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND, f"{_et} not found", code=1021, headers=rl_headers
            )
        from bormosklad.modules.finance.schemas import PaymentUpdate
        from bormosklad.modules.finance.service import update_payment

        upd_fields: dict[str, Any] = {}
        if "name" in body:
            upd_fields["doc_number"] = body["name"]
        if "paymentPurpose" in body:
            upd_fields["purpose"] = body["paymentPurpose"]
        if "applicable" in body:
            upd_fields["applicable"] = bool(body["applicable"])
        if "sum" in body:
            upd_fields["amount_minor"] = MinorMoney(int(kopeks_to_minor(int(body["sum"]))))
        updated = await update_payment(pool, auth.tenant_id, entity_id, PaymentUpdate(**upd_fields))
        if updated is None:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND, f"{_et} not found", code=1021, headers=rl_headers
            )
        return remap_json_response(
            _serialize_finance_row(_et, updated.model_dump(), _base_url(request)),
            headers=rl_headers,
        )


for _fin_et, _fin_dir in FINANCE_ENTITY_TYPES.items():
    _register_finance_entity(_fin_et, _fin_dir)


@extended_router.get("/entity/bundle/{bundle_id}/components")
async def remap_get_bundle_components(
    bundle_id: UUID,
    request: Request,
    auth: Annotated[AuthContext, Depends(_get_auth_dep())],
) -> Response:
    _require_scope(auth, "catalog:read")
    rl_headers = await _rate_limit(request, auth)
    pool = request.app.state.db_pool
    async with tenant_tx(pool, auth.tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT bc.component_id, bc.quantity, a.kind
            FROM bundle_components AS bc
            JOIN assortment AS a
              ON a.tenant_id = bc.tenant_id AND a.id = bc.component_id
            WHERE bc.tenant_id = %s AND bc.bundle_id = %s
            ORDER BY bc.component_id
            """,
            (auth.tenant_id, bundle_id),
        )
        rows = await cur.fetchall()
    base = _base_url(request)
    out = [
        {
            "quantity": str(r["quantity"]),
            "assortment": _meta_ref(base, str(r["kind"] or "product"), r["component_id"]),
        }
        for r in rows
    ]
    return remap_json_response(
        {
            "meta": build_meta_array(
                base, f"bundle/{bundle_id}/components", size=len(out), limit=100, offset=0
            ),
            "rows": out,
        },
        headers=rl_headers,
    )


@extended_router.post("/entity/bundle/{bundle_id}/components")
async def remap_set_bundle_components(
    bundle_id: UUID,
    request: Request,
    auth: Annotated[AuthContext, Depends(_get_auth_dep())],
) -> Response:
    from bormosklad.core.money import Qty
    from bormosklad.modules.catalog.schemas import BundleComponentInput
    from bormosklad.modules.catalog.service import set_bundle_components

    _require_scope(auth, "catalog:write")
    await _rate_limit(request, auth)
    raw: Any = await request.json()
    items: list[dict[str, Any]] = (
        cast("list[dict[str, Any]]", raw)
        if isinstance(raw, list)
        else cast("list[dict[str, Any]]", cast("dict[str, Any]", raw).get("rows", []))
    )
    pool = request.app.state.db_pool
    components: list[BundleComponentInput] = []
    for item in items:
        comp_id = _extract_id(item, "assortment")
        if comp_id is None:
            continue
        components.append(
            BundleComponentInput(
                component_id=comp_id,
                quantity=Qty(Decimal(str(item.get("quantity", "1")))),
            )
        )
    await set_bundle_components(pool, auth.tenant_id, bundle_id, components)
    return await remap_get_bundle_components(bundle_id, request, auth)
