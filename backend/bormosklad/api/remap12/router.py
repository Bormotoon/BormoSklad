"""MoySklad Remap 1.2 compatibility router (/api/remap/1.2/)."""

from __future__ import annotations

import base64
import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any, cast
from uuid import UUID

if TYPE_CHECKING:
    from psycopg import AsyncConnection

import bormosklad_core
import orjson
import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from bormosklad.api.auth import (
    AuthContext,
    is_token_revoked,
    issue_scoped_token,
    rotate_active_remap_token,
    verify_scoped_token,
)
from bormosklad.api.remap12.dataloader import batch_expand_entities
from bormosklad.api.remap12.filter_compiler import (
    compile_remap_filter,
    compile_remap_order,
    escape_like,
)
from bormosklad.api.remap12.meta import build_meta as make_meta
from bormosklad.api.remap12.meta import build_meta_array
from bormosklad.api.remap12.ratelimit import TokenRateLimiter, default_rate_limiter
from bormosklad.api.remap12.serializers import (
    RemapCounterpartyPayload,
    RemapDocumentPayload,
    RemapOrganizationPayload,
    RemapProductPayload,
    RemapRef,
    RemapStorePayload,
    kopeks_to_minor,
    mask_cost_fields,
    parse_remap_dt,
    ref_to_uuid,
    remap_json_response,
    serialize_assortment_remap,
    serialize_counterparty_remap,
    serialize_document_remap,
    serialize_organization_remap,
    serialize_store_remap,
)
from bormosklad.api.v2.deps import has_scope
from bormosklad.core.config import get_settings
from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.errors import AuthenticationError, BormoSkladError, PermissionDeniedError
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.currencies_discounts import DiscountType
from bormosklad.modules.catalog.files_service import (
    EntityFileCreate,
    list_entity_files,
    save_entity_file,
)
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    AssortmentUpdate,
    CounterpartyCreate,
    CounterpartyUpdate,
    OrganizationCreate,
    WarehouseCreate,
    WarehouseUpdate,
)
from bormosklad.modules.catalog.service import (
    create_assortment_in_tx,
    create_counterparty_in_tx,
    create_organization_in_tx,
    create_warehouse_in_tx,
    update_assortment_in_tx,
    update_counterparty_in_tx,
    update_warehouse_in_tx,
)
from bormosklad.modules.catalog.tables import (
    assortment_table,
    bonus_transactions_table,
    counterparties_table,
    currencies_table,
    discounts_table,
    organizations_table,
    warehouses_table,
)
from bormosklad.modules.docs import service as docs_service
from bormosklad.modules.docs.schemas import (
    DocType,
    DocumentCreate,
    DocumentLineCreate,
    DocumentUpdate,
)
from bormosklad.modules.docs.service import get_document
from bormosklad.modules.docs.tables import documents_table
from bormosklad.modules.iam import service as iam_service
from bormosklad.modules.iam.rbac import authenticate_employee_by_login, check_employee_abac
from bormosklad.modules.integrations.edo.upd503 import export_upd_503_xml
from bormosklad.modules.integrations.webhooks import enqueue_webhook_deliveries
from bormosklad.modules.printing.service import (
    enrich_document_for_print,
    render_document_pdf_bytes,
)
from bormosklad.services.posting import (
    create_document_in_tx,
    delete_document_in_tx,
    update_document_in_tx,
)

MAX_BULK_ITEMS = 1000
MAX_BODY_BYTES = 20 * 1024 * 1024

DOC_TYPES: frozenset[str] = frozenset(
    {
        "customerorder",
        "purchaseorder",
        "supply",
        "enter",
        "salesreturn",
        "demand",
        "loss",
        "purchasereturn",
        "move",
        "retaildemand",
        "retailsalesreturn",
        "processing",
        "inventory",
        "invoiceout",
        "invoicein",
        "factureout",
        "facturein",
        "commissionreportin",
        "commissionreportout",
        "internalorder",
        "pricelist",
    }
)

remap12_router = APIRouter(prefix="/api/remap/1.2", tags=["remap1.2"])


def remap_error_response(
    status_code: int,
    message: str,
    *,
    code: int = 1000,
    parameter: str | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    err: dict[str, Any] = {"error": message, "code": code}
    if parameter is not None:
        err["parameter"] = parameter
    return JSONResponse(status_code=status_code, content={"errors": [err]}, headers=headers)


async def _resolve_basic_auth(
    request: Request,
    raw_basic: str,
) -> AuthContext:
    try:
        decoded = base64.b64decode(raw_basic).decode("utf-8")
        login, password = decoded.split(":", 1)
    except Exception as exc:
        raise AuthenticationError("Invalid Basic Auth header") from exc

    if "@" in login:
        emp_login, slug = login.split("@", 1)
    else:
        emp_login, slug = login, login

    pool = request.app.state.db_pool
    async with pool.connection() as conn, conn.transaction():
        tenant = await iam_service.get_tenant_by_slug(conn, slug)
    if tenant is None:
        raise AuthenticationError("Invalid login or password")

    async with tenant_tx(pool, tenant.id) as conn:
        emp, can_view_cost, scopes = await authenticate_employee_by_login(
            conn,
            tenant_id=tenant.id,
            login=emp_login,
            password=password,
        )

    return AuthContext(
        tenant_id=tenant.id,
        actor_id=emp.id,
        can_view_cost=can_view_cost,
        scopes=scopes,
        token_id=f"basic:{login}",
    )


async def get_remap_auth(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> AuthContext:
    settings = get_settings()
    if settings.strict_remap_gzip:
        accept_enc = request.headers.get("accept-encoding", "")
        if "gzip" not in accept_enc.lower():
            raise StrictGzipRequiredError

    if not authorization:
        raise AuthenticationError("Missing Authorization header")

    if authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        ctx = verify_scoped_token(token)
        if await is_token_revoked(request.app.state.db_pool, ctx.tenant_id, ctx.token_id):
            raise AuthenticationError("Token was revoked")
        return ctx

    if authorization.startswith("Basic "):
        return await _resolve_basic_auth(request, authorization.removeprefix("Basic ").strip())

    raise AuthenticationError("Unsupported Authorization scheme")


class StrictGzipRequiredError(Exception):
    pass


def check_rate_limit(auth: AuthContext) -> dict[str, str]:
    decision = default_rate_limiter.check(auth.token_id)
    headers = default_rate_limiter.headers(decision)
    if not decision.allowed:
        raise RateLimitExceededError(headers)
    return headers


async def check_rate_limit_db(request: Request, auth: AuthContext) -> dict[str, str]:
    pool = getattr(request.app.state, "db_pool", None)
    key = f"api:{auth.token_id}"
    decision = (
        await default_rate_limiter.check_db(pool, key)
        if pool is not None
        else default_rate_limiter.check(key)
    )
    headers = default_rate_limiter.headers(decision)
    if not decision.allowed:
        raise RateLimitExceededError(headers)
    return headers


class RateLimitExceededError(Exception):
    def __init__(self, headers: dict[str, str]) -> None:
        super().__init__("Rate limit exceeded")
        self.headers = headers


def _register_subrouters_early() -> None:
    from bormosklad.api.remap12.context_and_ops import ops_router
    from bormosklad.api.remap12.extended_entities import extended_router
    from bormosklad.api.remap12.reports import reports_router

    remap12_router.include_router(reports_router)
    remap12_router.include_router(ops_router)
    remap12_router.include_router(extended_router)


_register_subrouters_early()


_login_rate_limiter = TokenRateLimiter(limit=20, window_ms=60_000)


def _extract_client_ip(request: Request) -> str:
    peer_ip = request.client.host if request.client else "unknown"
    trusted = get_settings().trusted_proxies
    if trusted and peer_ip in trusted:
        xff = request.headers.get("X-Forwarded-For", "").strip()
        if xff:
            return xff.split(",", 1)[0].strip() or peer_ip
    return peer_ip


@remap12_router.post("/security/token")
async def remap_security_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    strict_revoke: Annotated[bool, Query()] = False,
) -> JSONResponse:
    if not authorization or not authorization.startswith("Basic "):
        return remap_error_response(
            status.HTTP_401_UNAUTHORIZED,
            "Basic Authorization required",
            code=1056,
        )
    client_ip = _extract_client_ip(request)
    raw_basic = authorization.removeprefix("Basic ").strip()
    try:
        login_part = base64.b64decode(raw_basic).decode("utf-8").split(":", 1)[0]
    except Exception:
        login_part = "invalid"
    pool = getattr(request.app.state, "db_pool", None)
    rl_key = f"login:{client_ip}:{login_part}"
    rl_decision = (
        await _login_rate_limiter.check_db(pool, rl_key)
        if pool is not None
        else _login_rate_limiter.check(rl_key)
    )
    if not rl_decision.allowed:
        raise RateLimitExceededError(_login_rate_limiter.headers(rl_decision))
    ctx = await _resolve_basic_auth(request, raw_basic)
    token = issue_scoped_token(
        tenant_id=ctx.tenant_id,
        actor_id=ctx.actor_id,
        can_view_cost=ctx.can_view_cost,
        scopes=ctx.scopes,
    )
    if strict_revoke:
        new_ctx = verify_scoped_token(token)
        await rotate_active_remap_token(
            request.app.state.db_pool,
            ctx.tenant_id,
            ctx.token_id,
            new_ctx.token_id,
            datetime.fromtimestamp(new_ctx.exp, tz=UTC),
        )
    return JSONResponse(status_code=status.HTTP_200_OK, content={"access_token": token})


async def get_tenant_tz(pool: Any, tenant_id: UUID) -> str:
    async with pool.connection() as conn, conn.transaction():
        t = await iam_service.get_tenant_by_id(conn, tenant_id)
        return t.timezone if t is not None else "Europe/Moscow"


_get_tenant_tz = get_tenant_tz


async def _load_attr_types(
    conn: Any,
    tenant_id: UUID,
    entity_type: str,
    filter_expr: str | None,
) -> dict[UUID, str]:
    if not filter_expr or (
        "attr." not in filter_expr and "/metadata/attributes/" not in filter_expr
    ):
        return {}
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, attr_type
            FROM attribute_definitions
            WHERE tenant_id = %s AND entity_type = %s
            """,
            (tenant_id, entity_type),
        )
        return {row["id"]: str(row["attr_type"]) for row in await cur.fetchall()}


def _require_remap_scope(auth: AuthContext, entity_type: str, action: str) -> None:
    domain = "docs" if entity_type in DOC_TYPES else "catalog"
    required = f"{domain}:{action}"
    if not has_scope(auth, required):
        raise PermissionDeniedError(f"Missing required scope: {required}")


async def _attach_doc_position_stocks(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    docs_with_lines: list[tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]],
    allowed_wh: list[UUID] | None,
    can_view_cost: bool,
) -> None:
    """Batch-load `stock_balances` and attach `stock` to each serialized document position."""
    assortment_ids = list(
        {
            lr["assortment_id"]
            for _, lines, _ in docs_with_lines
            for lr in lines
            if lr.get("assortment_id") is not None
        }
    )
    if not assortment_ids:
        return
    wh_ids = list({d["warehouse_id"] for d, _, _ in docs_with_lines if d.get("warehouse_id")})
    by_wh_sku: dict[tuple[UUID, UUID], dict[str, Any]] = {}
    if wh_ids:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT warehouse_id, assortment_id,
                       stock_qty, reserve_qty, intransit_qty, available_qty, total_cost_minor
                FROM stock_balances
                WHERE tenant_id = %s
                  AND warehouse_id = ANY(%s)
                  AND assortment_id = ANY(%s)
                  AND (%s::uuid[] IS NULL OR warehouse_id = ANY(%s::uuid[]))
                """,
                (tenant_id, wh_ids, assortment_ids, allowed_wh, allowed_wh),
            )
            for sr in await cur.fetchall():
                by_wh_sku[(sr["warehouse_id"], sr["assortment_id"])] = sr

    for doc_row, lines, serialized in docs_with_lines:
        wh_id: UUID | None = doc_row.get("warehouse_id")
        if wh_id is not None and allowed_wh is not None and wh_id not in allowed_wh:
            continue
        pos_rows = serialized.get("positions", {}).get("rows", [])
        for lr, pos_dict in zip(lines, pos_rows, strict=False):
            sr = by_wh_sku.get((wh_id, lr["assortment_id"])) if wh_id is not None else None
            stock_obj: dict[str, Any] = {
                "quantity": Decimal(str(sr["stock_qty"])) if sr else Decimal("0"),
                "reserve": Decimal(str(sr["reserve_qty"])) if sr else Decimal("0"),
                "intransit": Decimal(str(sr["intransit_qty"])) if sr else Decimal("0"),
                "available": Decimal(str(sr["available_qty"])) if sr else Decimal("0"),
            }
            if can_view_cost:
                stock_obj["cost"] = int(sr["total_cost_minor"]) if sr else 0
            pos_dict["stock"] = stock_obj


def _has_filter_field(filter_expr: str | None, field: str) -> bool:
    if not filter_expr:
        return False
    return any(c.field == field for c in bormosklad_core.parse_remap_filter(filter_expr))


@remap12_router.get("/entity/{entity_type}")
async def remap_list_entities(
    entity_type: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    filter_expr: Annotated[str | None, Query(alias="filter")] = None,
    search: Annotated[str | None, Query()] = None,
    order: Annotated[str | None, Query()] = None,
    expand: Annotated[str | None, Query()] = None,
    fields: Annotated[str | None, Query()] = None,
    group_by: Annotated[str | None, Query(alias="groupBy")] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Response:
    _require_remap_scope(auth, entity_type, "read")
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    base_url = get_settings().base_url
    tz_name = await _get_tenant_tz(pool, auth.tenant_id)

    async with tenant_tx(pool, auth.tenant_id) as conn:
        rows_out: list[dict[str, Any]] = []
        total_size = 0

        if entity_type in ("product", "assortment", "variant", "bundle", "service"):
            filter_target = (
                "product"
                if entity_type in ("product", "variant", "bundle", "service")
                else "assortment"
            )
            attr_types = await _load_attr_types(conn, auth.tenant_id, filter_target, filter_expr)
            preds = compile_remap_filter(
                filter_target, filter_expr, tz_name=tz_name, attr_types=attr_types
            )
            stmt = sa.select(assortment_table).where(
                assortment_table.c.tenant_id == auth.tenant_id,
                *preds,
            )
            if entity_type in ("product", "variant", "bundle", "service"):
                stmt = stmt.where(assortment_table.c.kind == entity_type)
            elif group_by is not None:
                if group_by == "product":
                    stmt = stmt.where(
                        sa.or_(
                            assortment_table.c.kind == "product",
                            assortment_table.c.kind == "bundle",
                            assortment_table.c.kind == "service",
                        )
                    )
                elif group_by == "variant":
                    stmt = stmt.where(
                        sa.or_(
                            assortment_table.c.kind == "product",
                            assortment_table.c.kind == "variant",
                            assortment_table.c.kind == "bundle",
                            assortment_table.c.kind == "service",
                        )
                    )
                elif group_by != "consignment":
                    raise BormoSkladError(f"Unsupported groupBy value: {group_by}", code=1005)
            if not _has_filter_field(filter_expr, "archived"):
                stmt = stmt.where(assortment_table.c.archived.is_(False))
            if search:
                stmt = stmt.where(
                    assortment_table.c.name.ilike(f"%{escape_like(search)}%", escape="\\")
                )
            orders = compile_remap_order("product", order, assortment_table.c.id)
            count_row = await fetch_one_sa(
                conn, sa.select(sa.func.count().label("cnt")).select_from(stmt.subquery())
            )
            total_size = int(count_row["cnt"]) if count_row else 0
            page = await fetch_all_sa(conn, stmt.order_by(*orders).limit(limit).offset(offset))

            stock_by_item: dict[UUID, dict[str, Any]] = {}
            if fields == "stock" and page:
                allowed_wh_stock: list[UUID] | None = None
                if auth.actor_id is not None:
                    emp_stock = await check_employee_abac(
                        conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
                    )
                    if emp_stock.allowed_warehouse_ids:
                        allowed_wh_stock = emp_stock.allowed_warehouse_ids
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        """
                        SELECT assortment_id,
                               SUM(stock_qty) AS stock_qty,
                               SUM(reserve_qty) AS reserve_qty,
                               SUM(intransit_qty) AS intransit_qty,
                               SUM(available_qty) AS available_qty
                        FROM stock_balances
                        WHERE tenant_id = %s AND assortment_id = ANY(%s)
                          AND (%s::uuid[] IS NULL OR warehouse_id = ANY(%s::uuid[]))
                        GROUP BY assortment_id
                        """,
                        (
                            auth.tenant_id,
                            [r["id"] for r in page],
                            allowed_wh_stock,
                            allowed_wh_stock,
                        ),
                    )
                    for sr in await cur.fetchall():
                        stock_by_item[sr["assortment_id"]] = sr

            rows_out = [
                serialize_assortment_remap(
                    r,
                    base_url=base_url,
                    tz_name=tz_name,
                    can_view_cost=auth.can_view_cost,
                    stock_row=stock_by_item.get(r["id"]),
                )
                for r in page
            ]

        elif entity_type == "counterparty":
            attr_types = await _load_attr_types(conn, auth.tenant_id, "counterparty", filter_expr)
            preds = compile_remap_filter(
                "counterparty", filter_expr, tz_name=tz_name, attr_types=attr_types
            )
            stmt = sa.select(counterparties_table).where(
                counterparties_table.c.tenant_id == auth.tenant_id,
                *preds,
            )
            if not _has_filter_field(filter_expr, "archived"):
                stmt = stmt.where(counterparties_table.c.archived.is_(False))
            if search:
                stmt = stmt.where(
                    counterparties_table.c.name.ilike(f"%{escape_like(search)}%", escape="\\")
                )
            orders = compile_remap_order("counterparty", order, counterparties_table.c.id)
            count_row = await fetch_one_sa(
                conn, sa.select(sa.func.count().label("cnt")).select_from(stmt.subquery())
            )
            total_size = int(count_row["cnt"]) if count_row else 0
            page = await fetch_all_sa(conn, stmt.order_by(*orders).limit(limit).offset(offset))
            rows_out = [
                serialize_counterparty_remap(r, base_url=base_url, tz_name=tz_name) for r in page
            ]

        elif entity_type == "organization":
            preds = compile_remap_filter("organization", filter_expr, tz_name=tz_name)
            stmt = sa.select(organizations_table).where(
                organizations_table.c.tenant_id == auth.tenant_id,
                *preds,
            )
            if not _has_filter_field(filter_expr, "archived"):
                stmt = stmt.where(organizations_table.c.archived.is_(False))
            if search:
                stmt = stmt.where(
                    organizations_table.c.name.ilike(f"%{escape_like(search)}%", escape="\\")
                )
            orders = compile_remap_order("organization", order, organizations_table.c.id)
            count_row = await fetch_one_sa(
                conn, sa.select(sa.func.count().label("cnt")).select_from(stmt.subquery())
            )
            total_size = int(count_row["cnt"]) if count_row else 0
            page = await fetch_all_sa(conn, stmt.order_by(*orders).limit(limit).offset(offset))
            rows_out = [
                serialize_organization_remap(r, base_url=base_url, tz_name=tz_name) for r in page
            ]

        elif entity_type == "store":
            preds = compile_remap_filter("store", filter_expr, tz_name=tz_name)
            stmt = sa.select(warehouses_table).where(
                warehouses_table.c.tenant_id == auth.tenant_id,
                *preds,
            )
            if not _has_filter_field(filter_expr, "archived"):
                stmt = stmt.where(warehouses_table.c.archived.is_(False))
            if search:
                stmt = stmt.where(
                    warehouses_table.c.name.ilike(f"%{escape_like(search)}%", escape="\\")
                )
            orders = compile_remap_order("store", order, warehouses_table.c.id)
            count_row = await fetch_one_sa(
                conn, sa.select(sa.func.count().label("cnt")).select_from(stmt.subquery())
            )
            total_size = int(count_row["cnt"]) if count_row else 0
            page = await fetch_all_sa(conn, stmt.order_by(*orders).limit(limit).offset(offset))
            rows_out = [serialize_store_remap(r, base_url=base_url) for r in page]

        elif entity_type == "currency":
            stmt = sa.select(currencies_table).where(
                currencies_table.c.tenant_id == auth.tenant_id,
                currencies_table.c.archived.is_(False),
            )
            count_row = await fetch_one_sa(
                conn, sa.select(sa.func.count().label("cnt")).select_from(stmt.subquery())
            )
            total_size = int(count_row["cnt"]) if count_row else 0
            page = await fetch_all_sa(
                conn, stmt.order_by(currencies_table.c.code).limit(limit).offset(offset)
            )
            rows_out = [
                {
                    "meta": make_meta(base_url, "currency", r["id"]),
                    "id": str(r["id"]),
                    "name": r["name"],
                    "fullName": r.get("full_name") or r["name"],
                    "code": r["code"],
                    "isoCode": r["code"],
                    "rate": str(r["rate"]),
                    "multiplicity": int(r["multiplicity"]),
                    "default": bool(r["is_default"]),
                    "indirect": bool(r["is_indirect"]),
                    "archived": bool(r["archived"]),
                }
                for r in page
            ]

        elif entity_type in (
            "discount",
            "accumulationdiscount",
            "personaldiscount",
            "bonusprogram",
        ):
            stmt = sa.select(discounts_table).where(discounts_table.c.tenant_id == auth.tenant_id)
            if entity_type == "accumulationdiscount":
                stmt = stmt.where(discounts_table.c.discount_type == "accumulation")
            elif entity_type == "personaldiscount":
                stmt = stmt.where(discounts_table.c.discount_type == "personal")
            elif entity_type == "bonusprogram":
                stmt = stmt.where(discounts_table.c.discount_type == "bonus_program")
            count_row = await fetch_one_sa(
                conn, sa.select(sa.func.count().label("cnt")).select_from(stmt.subquery())
            )
            total_size = int(count_row["cnt"]) if count_row else 0
            page = await fetch_all_sa(
                conn, stmt.order_by(discounts_table.c.created_at.desc()).limit(limit).offset(offset)
            )
            rows_out = [
                {
                    "meta": make_meta(base_url, entity_type, r["id"]),
                    "id": str(r["id"]),
                    "name": r["name"],
                    "active": bool(r["active"]),
                    "discountType": r["discount_type"],
                    "discountBps": int(r["discount_bps"]),
                    "levels": r["levels_json"],
                    "accrualBps": int(r["accrual_bps"]),
                    "maxPayBps": int(r["max_pay_bps"]),
                }
                for r in page
            ]

        elif entity_type == "bonustransaction":
            stmt = sa.select(bonus_transactions_table).where(
                bonus_transactions_table.c.tenant_id == auth.tenant_id
            )
            count_row = await fetch_one_sa(
                conn, sa.select(sa.func.count().label("cnt")).select_from(stmt.subquery())
            )
            total_size = int(count_row["cnt"]) if count_row else 0
            page = await fetch_all_sa(
                conn,
                stmt.order_by(bonus_transactions_table.c.moment.desc()).limit(limit).offset(offset),
            )
            rows_out = [
                {
                    "meta": make_meta(base_url, "bonustransaction", r["id"]),
                    "id": str(r["id"]),
                    "transactionType": r["transaction_type"],
                    "bonusValue": int(r["bonus_value_minor"]),
                    "moment": r["moment"].isoformat(),
                    "agent": {"meta": make_meta(base_url, "counterparty", r["counterparty_id"])},
                }
                for r in page
            ]

        elif entity_type in DOC_TYPES:
            allowed_wh: list[UUID] | None = None
            emp_dept_id: UUID | None = None
            if auth.actor_id is not None:
                emp = await check_employee_abac(
                    conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
                )
                if emp.allowed_warehouse_ids:
                    allowed_wh = emp.allowed_warehouse_ids
                emp_dept_id = emp.department_id
            attr_types = await _load_attr_types(conn, auth.tenant_id, "document", filter_expr)
            preds = compile_remap_filter(
                "document", filter_expr, tz_name=tz_name, attr_types=attr_types
            )
            parsed_clauses = bormosklad_core.parse_remap_filter(filter_expr) if filter_expr else []
            has_is_deleted_filter = any(c.field == "isDeleted" for c in parsed_clauses)
            stmt = sa.select(documents_table).where(
                documents_table.c.tenant_id == auth.tenant_id,
                documents_table.c.doc_type == entity_type,
                *preds,
            )
            if allowed_wh is not None:
                stmt = stmt.where(
                    sa.or_(
                        documents_table.c.warehouse_id.is_(None),
                        documents_table.c.warehouse_id
                        == sa.any_(sa.literal(allowed_wh, sa.ARRAY(sa.Uuid))),
                    )
                )
            if auth.actor_id is not None:
                if emp_dept_id is not None:
                    stmt = stmt.where(
                        sa.or_(
                            documents_table.c.shared.is_(True),
                            documents_table.c.department_id.is_(None),
                            documents_table.c.department_id == emp_dept_id,
                        )
                    )
                else:
                    stmt = stmt.where(
                        sa.or_(
                            documents_table.c.shared.is_(True),
                            documents_table.c.department_id.is_(None),
                        )
                    )
            if not has_is_deleted_filter:
                stmt = stmt.where(documents_table.c.deleted_at.is_(None))
            if search:
                stmt = stmt.where(
                    documents_table.c.doc_number.ilike(f"%{escape_like(search)}%", escape="\\")
                )
            orders = compile_remap_order("document", order, documents_table.c.moment)
            count_row = await fetch_one_sa(
                conn, sa.select(sa.func.count().label("cnt")).select_from(stmt.subquery())
            )
            total_size = int(count_row["cnt"]) if count_row else 0
            page = await fetch_all_sa(conn, stmt.order_by(*orders).limit(limit).offset(offset))
            doc_ids = [r["id"] for r in page]
            lines_by_doc: dict[UUID, list[dict[str, Any]]] = {did: [] for did in doc_ids}
            if doc_ids:
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        """
                        SELECT dl.*, a.kind AS assortment_kind
                        FROM document_lines AS dl
                        LEFT JOIN assortment AS a
                          ON a.tenant_id = dl.tenant_id AND a.id = dl.assortment_id
                        WHERE dl.tenant_id = %s AND dl.document_id = ANY(%s)
                        ORDER BY dl.line_no
                        """,
                        (auth.tenant_id, doc_ids),
                    )
                    for lr in await cur.fetchall():
                        lines_by_doc[lr["document_id"]].append(lr)
            rows_out = [
                serialize_document_remap(
                    r,
                    lines_by_doc.get(r["id"], []),
                    base_url=base_url,
                    tz_name=tz_name,
                    can_view_cost=auth.can_view_cost,
                )
                for r in page
            ]
            if fields == "stock" and page:
                await _attach_doc_position_stocks(
                    conn,
                    tenant_id=auth.tenant_id,
                    docs_with_lines=[
                        (r, lines_by_doc.get(r["id"], []), out_row)
                        for r, out_row in zip(page, rows_out, strict=True)
                    ],
                    allowed_wh=allowed_wh,
                    can_view_cost=auth.can_view_cost,
                )
            want_positions_rows = fields == "stock" or (
                expand is not None
                and any(seg.strip().startswith("positions") for seg in expand.split(","))
            )
            if not want_positions_rows:
                for out_row in rows_out:
                    pos_obj = out_row.get("positions")
                    if isinstance(pos_obj, dict):
                        cast("dict[str, Any]", pos_obj).pop("rows", None)
        else:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND,
                f"Unknown entity type: {entity_type}",
                code=1001,
                headers=rl_headers,
            )

        expand_allowed_wh: list[UUID] | None = None
        if auth.actor_id is not None:
            emp_exp = await check_employee_abac(
                conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
            )
            if emp_exp.allowed_warehouse_ids:
                expand_allowed_wh = emp_exp.allowed_warehouse_ids
        rows_out = await batch_expand_entities(
            conn,
            tenant_id=auth.tenant_id,
            base_url=base_url,
            rows=rows_out,
            expand_param=expand,
            limit=limit,
            can_view_cost=auth.can_view_cost,
            scopes=auth.scopes,
            allowed_warehouse_ids=expand_allowed_wh,
        )

    rows_out = mask_cost_fields(rows_out, can_view_cost=auth.can_view_cost)
    emp_href = f"{base_url.rstrip('/')}/api/remap/1.2/context/employee"
    extra_params: dict[str, str] = {}
    if filter_expr:
        extra_params["filter"] = filter_expr
    if search:
        extra_params["search"] = search
    if order:
        extra_params["order"] = order
    if expand:
        extra_params["expand"] = expand
    if fields:
        extra_params["fields"] = fields
    body = {
        "context": {"employee": {"meta": {"href": emp_href}}},
        "meta": build_meta_array(
            base_url,
            entity_type,
            size=total_size,
            limit=limit,
            offset=offset,
            extra_params=extra_params or None,
        ),
        "rows": rows_out,
    }
    return remap_json_response(body, headers=rl_headers)


@remap12_router.get("/entity/{entity_type}/metadata")
async def remap_entity_metadata(
    entity_type: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
) -> Response:
    _require_remap_scope(auth, entity_type, "read")
    rl_headers = await check_rate_limit_db(request, auth)
    base_url = get_settings().base_url
    pool = request.app.state.db_pool
    async with tenant_tx(pool, auth.tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, name, attr_type, required
            FROM attribute_definitions
            WHERE tenant_id = %s AND entity_type = %s
            ORDER BY name
            """,
            (auth.tenant_id, entity_type),
        )
        attrs = await cur.fetchall()
    return remap_json_response(
        {
            "meta": {
                "href": f"{base_url.rstrip('/')}/api/remap/1.2/entity/{entity_type}/metadata",
                "mediaType": "application/json",
            },
            "attributes": [
                {
                    "id": str(a["id"]),
                    "name": a["name"],
                    "type": a["attr_type"],
                    "required": bool(a["required"]),
                }
                for a in attrs
            ],
        },
        headers=rl_headers,
    )


@remap12_router.get("/entity/{entity_type}/{entity_id}")
async def remap_get_entity(
    entity_type: str,
    entity_id: UUID,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    expand: Annotated[str | None, Query()] = None,
    fields: Annotated[str | None, Query()] = None,
) -> Response:
    _require_remap_scope(auth, entity_type, "read")
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    base_url = get_settings().base_url
    tz_name = await _get_tenant_tz(pool, auth.tenant_id)

    async with tenant_tx(pool, auth.tenant_id) as conn:
        row_out: dict[str, Any] | None = None
        if entity_type in ("product", "assortment", "variant", "bundle", "service"):
            stmt = sa.select(assortment_table).where(
                assortment_table.c.tenant_id == auth.tenant_id,
                assortment_table.c.id == entity_id,
            )
            if entity_type in ("product", "variant", "bundle", "service"):
                stmt = stmt.where(assortment_table.c.kind == entity_type)
            row = await fetch_one_sa(conn, stmt)
            if row is not None:
                row_out = serialize_assortment_remap(
                    row, base_url=base_url, tz_name=tz_name, can_view_cost=auth.can_view_cost
                )
        elif entity_type == "counterparty":
            stmt = sa.select(counterparties_table).where(
                counterparties_table.c.tenant_id == auth.tenant_id,
                counterparties_table.c.id == entity_id,
            )
            row = await fetch_one_sa(conn, stmt)
            if row is not None:
                row_out = serialize_counterparty_remap(row, base_url=base_url, tz_name=tz_name)
        elif entity_type == "organization":
            stmt = sa.select(organizations_table).where(
                organizations_table.c.tenant_id == auth.tenant_id,
                organizations_table.c.id == entity_id,
            )
            row = await fetch_one_sa(conn, stmt)
            if row is not None:
                row_out = serialize_organization_remap(row, base_url=base_url, tz_name=tz_name)
        elif entity_type == "store":
            stmt = sa.select(warehouses_table).where(
                warehouses_table.c.tenant_id == auth.tenant_id,
                warehouses_table.c.id == entity_id,
            )
            row = await fetch_one_sa(conn, stmt)
            if row is not None:
                row_out = serialize_store_remap(row, base_url=base_url)
        elif entity_type == "currency":
            stmt = sa.select(currencies_table).where(
                currencies_table.c.tenant_id == auth.tenant_id,
                currencies_table.c.id == entity_id,
            )
            row = await fetch_one_sa(conn, stmt)
            if row is not None:
                row_out = {
                    "meta": make_meta(base_url, "currency", row["id"]),
                    "id": str(row["id"]),
                    "name": row["name"],
                    "fullName": row.get("full_name") or row["name"],
                    "code": row["code"],
                    "isoCode": row["code"],
                    "rate": str(row["rate"]),
                    "multiplicity": int(row["multiplicity"]),
                    "default": bool(row["is_default"]),
                    "indirect": bool(row["is_indirect"]),
                    "archived": bool(row["archived"]),
                }
        elif entity_type in (
            "discount",
            "accumulationdiscount",
            "personaldiscount",
            "bonusprogram",
        ):
            stmt = sa.select(discounts_table).where(
                discounts_table.c.tenant_id == auth.tenant_id,
                discounts_table.c.id == entity_id,
            )
            row = await fetch_one_sa(conn, stmt)
            if row is not None:
                row_out = {
                    "meta": make_meta(base_url, entity_type, row["id"]),
                    "id": str(row["id"]),
                    "name": row["name"],
                    "active": bool(row["active"]),
                    "discountType": row["discount_type"],
                    "discountBps": int(row["discount_bps"]),
                    "levels": row["levels_json"],
                    "accrualBps": int(row["accrual_bps"]),
                    "maxPayBps": int(row["max_pay_bps"]),
                }
        elif entity_type == "bonustransaction":
            stmt = sa.select(bonus_transactions_table).where(
                bonus_transactions_table.c.tenant_id == auth.tenant_id,
                bonus_transactions_table.c.id == entity_id,
            )
            row = await fetch_one_sa(conn, stmt)
            if row is not None:
                row_out = {
                    "meta": make_meta(base_url, "bonustransaction", row["id"]),
                    "id": str(row["id"]),
                    "transactionType": row["transaction_type"],
                    "bonusValue": int(row["bonus_value_minor"]),
                    "moment": row["moment"].isoformat(),
                    "agent": {"meta": make_meta(base_url, "counterparty", row["counterparty_id"])},
                }
        elif entity_type in DOC_TYPES:
            stmt = sa.select(documents_table).where(
                documents_table.c.tenant_id == auth.tenant_id,
                documents_table.c.doc_type == entity_type,
                documents_table.c.id == entity_id,
            )
            row = await fetch_one_sa(conn, stmt)
            if row is not None:
                if auth.actor_id is not None:
                    await check_employee_abac(
                        conn,
                        tenant_id=auth.tenant_id,
                        employee_id=auth.actor_id,
                        warehouse_id=row["warehouse_id"],
                        entity_department_id=row["department_id"],
                        shared=bool(row.get("shared", True)),
                    )
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        """
                        SELECT dl.*, a.kind AS assortment_kind
                        FROM document_lines AS dl
                        LEFT JOIN assortment AS a
                          ON a.tenant_id = dl.tenant_id AND a.id = dl.assortment_id
                        WHERE dl.tenant_id = %s AND dl.document_id = %s
                        ORDER BY dl.line_no
                        """,
                        (auth.tenant_id, entity_id),
                    )
                    lines = await cur.fetchall()
                row_out = serialize_document_remap(
                    row,
                    lines,
                    base_url=base_url,
                    tz_name=tz_name,
                    can_view_cost=auth.can_view_cost,
                )
                if fields == "stock":
                    get_allowed_wh: list[UUID] | None = None
                    if auth.actor_id is not None:
                        emp_get = await check_employee_abac(
                            conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
                        )
                        if emp_get.allowed_warehouse_ids:
                            get_allowed_wh = emp_get.allowed_warehouse_ids
                    await _attach_doc_position_stocks(
                        conn,
                        tenant_id=auth.tenant_id,
                        docs_with_lines=[(row, lines, row_out)],
                        allowed_wh=get_allowed_wh,
                        can_view_cost=auth.can_view_cost,
                    )
        else:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND,
                f"Unknown entity type: {entity_type}",
                code=1001,
                headers=rl_headers,
            )

        if row_out is None:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND, "Not found", code=1021, headers=rl_headers
            )

        if expand:
            expand_allowed_wh_one: list[UUID] | None = None
            if auth.actor_id is not None:
                emp_exp_one = await check_employee_abac(
                    conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
                )
                if emp_exp_one.allowed_warehouse_ids:
                    expand_allowed_wh_one = emp_exp_one.allowed_warehouse_ids
            expanded = await batch_expand_entities(
                conn,
                tenant_id=auth.tenant_id,
                base_url=base_url,
                rows=[row_out],
                expand_param=expand,
                limit=100,
                can_view_cost=auth.can_view_cost,
                scopes=auth.scopes,
                allowed_warehouse_ids=expand_allowed_wh_one,
            )
            row_out = expanded[0]

    return remap_json_response(
        mask_cost_fields(row_out, can_view_cost=auth.can_view_cost),
        headers=rl_headers,
    )


@remap12_router.get("/entity/{entity_type}/{entity_id}/positions")
async def remap_get_document_positions(
    entity_type: str,
    entity_id: UUID,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Response:
    _require_remap_scope(auth, entity_type, "read")
    rl_headers = await check_rate_limit_db(request, auth)
    if entity_type not in DOC_TYPES:
        return remap_error_response(
            status.HTTP_404_NOT_FOUND,
            f"Unknown document type: {entity_type}",
            code=1001,
            headers=rl_headers,
        )
    pool = request.app.state.db_pool
    base_url = get_settings().base_url
    tz_name = await _get_tenant_tz(pool, auth.tenant_id)
    async with tenant_tx(pool, auth.tenant_id) as conn:
        doc_row = await fetch_one_sa(
            conn,
            sa.select(documents_table).where(
                documents_table.c.tenant_id == auth.tenant_id,
                documents_table.c.doc_type == entity_type,
                documents_table.c.id == entity_id,
            ),
        )
        if doc_row is None:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND, "Not found", code=1021, headers=rl_headers
            )
        if auth.actor_id is not None:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=doc_row["warehouse_id"],
                entity_department_id=doc_row["department_id"],
                shared=bool(doc_row.get("shared", True)),
            )
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM document_lines
                WHERE tenant_id = %s AND document_id = %s
                """,
                (auth.tenant_id, entity_id),
            )
            cnt_row = await cur.fetchone()
            total_pos = int(cnt_row["cnt"]) if cnt_row else 0
            await cur.execute(
                """
                SELECT dl.*, a.kind AS assortment_kind
                FROM document_lines AS dl
                LEFT JOIN assortment AS a
                  ON a.tenant_id = dl.tenant_id AND a.id = dl.assortment_id
                WHERE dl.tenant_id = %s AND dl.document_id = %s
                ORDER BY dl.line_no
                LIMIT %s OFFSET %s
                """,
                (auth.tenant_id, entity_id, limit, offset),
            )
            lines = await cur.fetchall()
    serialized = serialize_document_remap(
        doc_row,
        lines,
        base_url=base_url,
        tz_name=tz_name,
        can_view_cost=auth.can_view_cost,
    )
    pos_rows = mask_cost_fields(serialized["positions"]["rows"], can_view_cost=auth.can_view_cost)
    return remap_json_response(
        {
            "meta": build_meta_array(
                base_url,
                f"{entity_type}/{entity_id}/positions",
                size=total_pos,
                limit=limit,
                offset=offset,
            ),
            "rows": pos_rows,
        },
        headers=rl_headers,
    )


async def _create_single_remap_entity_in_tx(
    conn: Any,
    tenant_id: UUID,
    entity_type: str,
    item: dict[str, Any],
    *,
    base_url: str,
    tz_name: str,
    can_view_cost: bool,
    disable_webhooks: bool = False,
) -> dict[str, Any]:
    if entity_type in ("product", "variant", "bundle", "service"):
        p = RemapProductPayload.model_validate(item)
        if not can_view_cost and "buyPrice" in p.model_fields_set:
            raise PermissionDeniedError("Cannot set buyPrice without can_view_cost")
        created = await create_assortment_in_tx(
            conn,
            tenant_id,
            AssortmentCreate(
                kind=entity_type,  # type: ignore[arg-type]
                name=p.name or "Unnamed",
                code=p.code,
                article=p.article,
                external_code=p.externalCode,
                sync_id=p.syncId,
                buy_price_minor=(
                    kopeks_to_minor(p.buyPrice.value) if p.buyPrice else kopeks_to_minor(0)
                ),
                sale_prices=p.salePrices or [],
                barcodes=p.barcodes or [],
                archived=bool(p.archived) if p.archived is not None else False,
            ),
        )
        return serialize_assortment_remap(
            created.model_dump(),
            base_url=base_url,
            tz_name=tz_name,
            can_view_cost=can_view_cost,
        )

    if entity_type == "counterparty":
        cp = RemapCounterpartyPayload.model_validate(item)
        created_cp = await create_counterparty_in_tx(
            conn,
            tenant_id,
            CounterpartyCreate(
                name=cp.name or "Unnamed",
                company_type=(cp.companyType or "legal"),  # type: ignore[arg-type]
                inn=cp.inn,
                kpp=cp.kpp,
                ogrn=cp.ogrn,
                email=cp.email,
                phone=cp.phone,
                legal_address=cp.legalAddress,
                actual_address=cp.actualAddress,
                code=cp.code,
                external_code=cp.externalCode,
                sync_id=cp.syncId,
                archived=bool(cp.archived) if cp.archived is not None else False,
            ),
        )
        return serialize_counterparty_remap(
            created_cp.model_dump(), base_url=base_url, tz_name=tz_name
        )

    if entity_type == "store":
        st_p = RemapStorePayload.model_validate(item)
        created_wh = await create_warehouse_in_tx(
            conn,
            tenant_id,
            WarehouseCreate(
                name=st_p.name or "Unnamed",
                code=st_p.code,
                archived=bool(st_p.archived) if st_p.archived is not None else False,
            ),
        )
        return serialize_store_remap(created_wh.model_dump(), base_url=base_url)

    if entity_type == "organization":
        org_p = RemapOrganizationPayload.model_validate(item)
        created_org = await create_organization_in_tx(
            conn,
            tenant_id,
            OrganizationCreate(
                name=org_p.name or "Unnamed",
                inn=org_p.inn,
                kpp=org_p.kpp,
                code=org_p.code,
                sync_id=org_p.syncId,
            ),
        )
        return serialize_organization_remap(
            created_org.model_dump(), base_url=base_url, tz_name=tz_name
        )

    if entity_type == "currency":
        cid = uuid7()
        code = str(item.get("isoCode") or item.get("code") or "USD").strip().upper()[:3]
        rate_val = Decimal(str(item.get("rate") or "1.0"))
        row = await fetch_one_sa(
            conn,
            sa.insert(currencies_table)
            .values(
                id=cid,
                tenant_id=tenant_id,
                code=code,
                name=str(item.get("name") or code),
                full_name=item.get("fullName"),
                rate=rate_val,
                multiplicity=int(item.get("multiplicity") or 1),
                is_default=bool(item.get("default", False)),
                is_indirect=bool(item.get("indirect", False)),
                archived=False,
                updated_at=datetime.now(UTC),
            )
            .returning(*currencies_table.c),
        )
        assert row is not None
        return {
            "meta": make_meta(base_url, "currency", row["id"]),
            "id": str(row["id"]),
            "name": row["name"],
            "code": row["code"],
            "isoCode": row["code"],
            "rate": str(row["rate"]),
            "multiplicity": int(row["multiplicity"]),
        }

    if entity_type in ("discount", "accumulationdiscount", "personaldiscount", "bonusprogram"):
        did = uuid7()
        dtype_map: dict[str, DiscountType] = {
            "accumulationdiscount": "accumulation",
            "personaldiscount": "personal",
            "bonusprogram": "bonus_program",
        }
        dtype: DiscountType = dtype_map.get(entity_type, "personal")
        row = await fetch_one_sa(
            conn,
            sa.insert(discounts_table)
            .values(
                id=did,
                tenant_id=tenant_id,
                name=str(item.get("name") or "Discount"),
                discount_type=dtype,
                discount_bps=int(item.get("discountBps") or 0),
                levels_json=Jsonb(list(item.get("levels") or [])),
                accrual_bps=int(item.get("accrualBps") or 0),
                max_pay_bps=int(item.get("maxPayBps") or 10_000),
                active=bool(item.get("active", True)),
                created_at=datetime.now(UTC),
            )
            .returning(*discounts_table.c),
        )
        assert row is not None
        return {
            "meta": make_meta(base_url, entity_type, row["id"]),
            "id": str(row["id"]),
            "name": row["name"],
            "active": bool(row["active"]),
            "discountType": row["discount_type"],
            "discountBps": int(row["discount_bps"]),
        }

    if entity_type == "bonustransaction":
        agent_id = ref_to_uuid(item.get("agent"))
        if agent_id is None:
            raise BormoSkladError("bonustransaction requires agent.meta.href", code=3000)
        bid = uuid7()
        now = datetime.now(UTC)
        tx_type = str(item.get("transactionType") or "EARNING").upper()
        val_minor = MinorMoney(int(item.get("bonusValue") or 0))
        row = await fetch_one_sa(
            conn,
            sa.insert(bonus_transactions_table)
            .values(
                id=bid,
                tenant_id=tenant_id,
                counterparty_id=agent_id,
                bonus_program_id=ref_to_uuid(item.get("bonusProgram")),
                document_id=None,
                transaction_type=tx_type,
                bonus_value_minor=int(val_minor),
                moment=now,
                created_at=now,
            )
            .returning(*bonus_transactions_table.c),
        )
        assert row is not None
        return {
            "meta": make_meta(base_url, "bonustransaction", row["id"]),
            "id": str(row["id"]),
            "transactionType": row["transaction_type"],
            "bonusValue": int(row["bonus_value_minor"]),
            "moment": row["moment"].isoformat(),
        }

    if entity_type in DOC_TYPES:
        dp = RemapDocumentPayload.model_validate(item)
        org_id = ref_to_uuid(dp.organization)
        if org_id is None:
            raise BormoSkladError("Document requires organization.meta.href", code=3000)
        doc_type: DocType = entity_type  # type: ignore[assignment]
        lines: list[DocumentLineCreate] = []
        for pos in dp.positions or []:
            assort_id = ref_to_uuid(pos.assortment)
            if assort_id is None:
                raise BormoSkladError("Document position requires assortment.meta.href", code=1033)
            lines.append(
                DocumentLineCreate(
                    assortment_id=assort_id,
                    quantity=Qty(pos.quantity),
                    price_minor=kopeks_to_minor(pos.price),
                    discount_bps=int((pos.discount * Decimal("100")).to_integral_value()),
                    vat_rate=pos.vat,
                    reserve_qty=Qty(pos.reserve),
                )
            )
        created_doc = await create_document_in_tx(
            conn,
            tenant_id,
            DocumentCreate(
                doc_type=doc_type,
                doc_number=dp.name or "0001",
                moment=parse_remap_dt(dp.moment, tz_name) if dp.moment else None,
                applicable=bool(dp.applicable) if dp.applicable is not None else False,
                organization_id=org_id,
                counterparty_id=ref_to_uuid(dp.agent),
                warehouse_id=ref_to_uuid(dp.store),
                target_wh_id=ref_to_uuid(dp.targetStore),
                sync_id=dp.syncId,
                external_code=dp.externalCode,
                positions=lines,
            ),
            disable_webhooks=disable_webhooks,
        )
        d_dict = created_doc.model_dump()
        return serialize_document_remap(
            d_dict,
            d_dict["positions"],
            base_url=base_url,
            tz_name=tz_name,
            can_view_cost=can_view_cost,
        )

    raise BormoSkladError(f"Unsupported entity type: {entity_type}", code=1001)


async def _check_remap_doc_create_abac(pool: Any, auth: AuthContext, item: dict[str, Any]) -> None:
    if auth.actor_id is None:
        return
    store_ref = item.get("store")
    wh_id = ref_to_uuid(RemapRef.model_validate(store_ref)) if isinstance(store_ref, dict) else None
    target_ref = item.get("targetStore")
    target_wh_id = (
        ref_to_uuid(RemapRef.model_validate(target_ref)) if isinstance(target_ref, dict) else None
    )
    async with tenant_tx(pool, auth.tenant_id) as conn:
        await check_employee_abac(
            conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id, warehouse_id=wh_id
        )
        if target_wh_id is not None and target_wh_id != wh_id:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=target_wh_id,
            )


def _extract_upsert_id(item: dict[str, Any]) -> UUID | None:
    raw_id = item.get("id")
    if raw_id is not None:
        try:
            return UUID(str(raw_id))
        except ValueError:
            return None
    meta = item.get("meta")
    if isinstance(meta, dict):
        try:
            return ref_to_uuid(RemapRef.model_validate({"meta": meta}))
        except Exception:
            return None
    return None


@remap12_router.post("/entity/{entity_type}")
async def remap_create_entity(
    entity_type: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    x_lognex_webhook_disable: Annotated[
        str | None, Header(alias="X-Lognex-WebHook-Disable")
    ] = None,
) -> Response:
    _require_remap_scope(auth, entity_type, "write")
    rl_headers = await check_rate_limit_db(request, auth)
    disable_webhooks = (x_lognex_webhook_disable or "").lower() == "true"
    raw_body = await request.body()
    if len(raw_body) > MAX_BODY_BYTES:
        return remap_error_response(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            "Payload exceeds 20 MB limit",
            code=1070,
            headers=rl_headers,
        )

    payload: Any = orjson.loads(raw_body)
    pool = request.app.state.db_pool
    base_url = get_settings().base_url
    tz_name = await _get_tenant_tz(pool, auth.tenant_id)

    if isinstance(payload, list):
        items_list = cast("list[dict[str, Any]]", payload)
        if len(items_list) > MAX_BULK_ITEMS:
            return remap_error_response(
                status.HTTP_400_BAD_REQUEST,
                f"Bulk array exceeds maximum of {MAX_BULK_ITEMS} items",
                code=1071,
                headers=rl_headers,
            )
        results: list[dict[str, Any]] = []
        for item in items_list:
            try:
                upsert_id = _extract_upsert_id(item)
                if upsert_id is not None:
                    async with tenant_tx(pool, auth.tenant_id) as conn:
                        upd_res = await _update_single_remap_entity_in_tx(
                            conn,
                            auth,
                            entity_type,
                            upsert_id,
                            item,
                            base_url=base_url,
                            tz_name=tz_name,
                            disable_webhooks=disable_webhooks,
                        )
                        if upd_res is not None:
                            await enqueue_webhook_deliveries(
                                conn,
                                tenant_id=auth.tenant_id,
                                entity_type=entity_type,
                                entity_id=upsert_id,
                                action="UPDATE",
                                payload=upd_res,
                                disable_webhooks=disable_webhooks,
                            )
                            results.append(
                                mask_cost_fields(upd_res, can_view_cost=auth.can_view_cost)
                            )
                            continue
                if entity_type in DOC_TYPES:
                    await _check_remap_doc_create_abac(pool, auth, item)
                async with tenant_tx(pool, auth.tenant_id) as conn:
                    res = await _create_single_remap_entity_in_tx(
                        conn,
                        auth.tenant_id,
                        entity_type,
                        item,
                        base_url=base_url,
                        tz_name=tz_name,
                        can_view_cost=auth.can_view_cost,
                        disable_webhooks=disable_webhooks,
                    )
                    await enqueue_webhook_deliveries(
                        conn,
                        tenant_id=auth.tenant_id,
                        entity_type=entity_type,
                        entity_id=UUID(str(res["id"])),
                        action="CREATE",
                        payload=res,
                        disable_webhooks=disable_webhooks,
                    )
                results.append(mask_cost_fields(res, can_view_cost=auth.can_view_cost))
            except BormoSkladError as exc:
                results.append({"errors": [{"error": exc.message, "code": exc.code}]})
            except Exception:
                results.append({"errors": [{"error": "Invalid entity payload", "code": 1000}]})
        return remap_json_response(results, headers=rl_headers)

    if entity_type in DOC_TYPES and isinstance(payload, dict):
        await _check_remap_doc_create_abac(pool, auth, cast("dict[str, Any]", payload))

    async with tenant_tx(pool, auth.tenant_id) as conn:
        created = await _create_single_remap_entity_in_tx(
            conn,
            auth.tenant_id,
            entity_type,
            cast("dict[str, Any]", payload),
            base_url=base_url,
            tz_name=tz_name,
            can_view_cost=auth.can_view_cost,
            disable_webhooks=disable_webhooks,
        )
        await enqueue_webhook_deliveries(
            conn,
            tenant_id=auth.tenant_id,
            entity_type=entity_type,
            entity_id=UUID(str(created["id"])),
            action="CREATE",
            payload=created,
            disable_webhooks=disable_webhooks,
        )
    return remap_json_response(
        mask_cost_fields(created, can_view_cost=auth.can_view_cost),
        headers=rl_headers,
    )


async def _update_single_remap_entity_in_tx(
    conn: Any,
    auth: AuthContext,
    entity_type: str,
    entity_id: UUID,
    raw: dict[str, Any],
    *,
    base_url: str,
    tz_name: str,
    disable_webhooks: bool = False,
) -> dict[str, Any] | None:
    if entity_type in ("product", "variant", "bundle", "service"):
        p = RemapProductPayload.model_validate(raw)
        upd_kwargs: dict[str, Any] = {}
        if "name" in p.model_fields_set:
            upd_kwargs["name"] = p.name
        if "code" in p.model_fields_set:
            upd_kwargs["code"] = p.code
        if "article" in p.model_fields_set:
            upd_kwargs["article"] = p.article
        if "externalCode" in p.model_fields_set:
            upd_kwargs["external_code"] = p.externalCode
        if "archived" in p.model_fields_set:
            upd_kwargs["archived"] = p.archived
        if "buyPrice" in p.model_fields_set:
            if not auth.can_view_cost:
                raise PermissionDeniedError("Cannot modify buyPrice without can_view_cost")
            upd_kwargs["buy_price_minor"] = (
                kopeks_to_minor(p.buyPrice.value) if p.buyPrice else kopeks_to_minor(0)
            )
        if "salePrices" in p.model_fields_set:
            upd_kwargs["sale_prices"] = p.salePrices
        if "barcodes" in p.model_fields_set:
            upd_kwargs["barcodes"] = p.barcodes

        updated = await update_assortment_in_tx(
            conn, auth.tenant_id, entity_id, AssortmentUpdate(**upd_kwargs)
        )
        if updated is None:
            return None
        return serialize_assortment_remap(
            updated.model_dump(),
            base_url=base_url,
            tz_name=tz_name,
            can_view_cost=auth.can_view_cost,
        )

    if entity_type == "counterparty":
        cp = RemapCounterpartyPayload.model_validate(raw)
        cp_kwargs: dict[str, Any] = {}
        field_map = {
            "name": "name",
            "companyType": "company_type",
            "inn": "inn",
            "kpp": "kpp",
            "ogrn": "ogrn",
            "email": "email",
            "phone": "phone",
            "legalAddress": "legal_address",
            "actualAddress": "actual_address",
            "code": "code",
            "externalCode": "external_code",
            "archived": "archived",
        }
        for src_f, dst_f in field_map.items():
            if src_f in cp.model_fields_set:
                cp_kwargs[dst_f] = getattr(cp, src_f)
        updated_cp = await update_counterparty_in_tx(
            conn, auth.tenant_id, entity_id, CounterpartyUpdate(**cp_kwargs)
        )
        if updated_cp is None:
            return None
        return serialize_counterparty_remap(
            updated_cp.model_dump(), base_url=base_url, tz_name=tz_name
        )

    if entity_type == "store":
        st_p = RemapStorePayload.model_validate(raw)
        wh_kwargs: dict[str, Any] = {}
        for f in ("name", "code", "archived"):
            if f in st_p.model_fields_set:
                wh_kwargs[f] = getattr(st_p, f)
        updated_wh = await update_warehouse_in_tx(
            conn, auth.tenant_id, entity_id, WarehouseUpdate(**wh_kwargs)
        )
        if updated_wh is None:
            return None
        return serialize_store_remap(updated_wh.model_dump(), base_url=base_url)

    if entity_type == "organization":
        org_p = RemapOrganizationPayload.model_validate(raw)
        org_kwargs: dict[str, Any] = {}
        for r_key, db_key in (
            ("name", "name"),
            ("inn", "inn"),
            ("kpp", "kpp"),
            ("code", "code"),
        ):
            if r_key in org_p.model_fields_set:
                org_kwargs[db_key] = getattr(org_p, r_key)
        if org_kwargs:
            org_stmt = (
                sa.update(organizations_table)
                .where(
                    organizations_table.c.tenant_id == auth.tenant_id,
                    organizations_table.c.id == entity_id,
                )
                .values(**org_kwargs)
                .returning(*organizations_table.c)
            )
        else:
            org_stmt = sa.select(organizations_table).where(
                organizations_table.c.tenant_id == auth.tenant_id,
                organizations_table.c.id == entity_id,
            )
        org_row = await fetch_one_sa(conn, org_stmt)
        if org_row is None:
            return None
        return serialize_organization_remap(org_row, base_url=base_url, tz_name=tz_name)

    if entity_type in DOC_TYPES:
        dp = RemapDocumentPayload.model_validate(raw)
        doc_kwargs: dict[str, Any] = {}
        if "name" in dp.model_fields_set:
            doc_kwargs["doc_number"] = dp.name
        if "moment" in dp.model_fields_set and dp.moment is not None:
            doc_kwargs["moment"] = parse_remap_dt(dp.moment, tz_name)
        if "applicable" in dp.model_fields_set:
            doc_kwargs["applicable"] = dp.applicable
        if "agent" in dp.model_fields_set:
            doc_kwargs["counterparty_id"] = ref_to_uuid(dp.agent)
        if "store" in dp.model_fields_set:
            doc_kwargs["warehouse_id"] = ref_to_uuid(dp.store)
        if "targetStore" in dp.model_fields_set:
            doc_kwargs["target_wh_id"] = ref_to_uuid(dp.targetStore)
        if "externalCode" in dp.model_fields_set:
            doc_kwargs["external_code"] = dp.externalCode
        if "positions" in dp.model_fields_set:
            pos_list: list[DocumentLineCreate] = []
            for pos in dp.positions or []:
                assort_id = ref_to_uuid(pos.assortment)
                if assort_id is None:
                    raise BormoSkladError(
                        "Document position requires assortment.meta.href", code=1033
                    )
                pos_list.append(
                    DocumentLineCreate(
                        assortment_id=assort_id,
                        quantity=Qty(pos.quantity),
                        price_minor=kopeks_to_minor(pos.price),
                        discount_bps=int((pos.discount * Decimal("100")).to_integral_value()),
                        vat_rate=pos.vat,
                        reserve_qty=Qty(pos.reserve),
                    )
                )
            doc_kwargs["positions"] = pos_list

        existing_doc = await docs_service.get_document_by_id(conn, auth.tenant_id, entity_id)
        if existing_doc is None or existing_doc.doc_type != entity_type:
            return None
        if auth.actor_id is not None:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=existing_doc.warehouse_id,
                entity_department_id=existing_doc.department_id,
                shared=existing_doc.shared,
            )
            new_wh = doc_kwargs.get("warehouse_id")
            if new_wh is not None and new_wh != existing_doc.warehouse_id:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=new_wh,
                    entity_department_id=existing_doc.department_id,
                    shared=existing_doc.shared,
                )
            if (
                existing_doc.target_wh_id is not None
                and existing_doc.target_wh_id != existing_doc.warehouse_id
            ):
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=existing_doc.target_wh_id,
                    entity_department_id=existing_doc.department_id,
                    shared=existing_doc.shared,
                )
            new_target_wh = doc_kwargs.get("target_wh_id")
            if new_target_wh is not None and new_target_wh != existing_doc.target_wh_id:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=new_target_wh,
                    entity_department_id=existing_doc.department_id,
                    shared=existing_doc.shared,
                )

        updated_doc = await update_document_in_tx(
            conn,
            auth.tenant_id,
            entity_id,
            DocumentUpdate(**doc_kwargs),
            disable_webhooks=disable_webhooks,
        )
        if updated_doc is None:
            return None
        d_dict = updated_doc.model_dump()
        return serialize_document_remap(
            d_dict,
            d_dict["positions"],
            base_url=base_url,
            tz_name=tz_name,
            can_view_cost=auth.can_view_cost,
        )

    raise BormoSkladError(f"Unknown entity type: {entity_type}", code=1001)


@remap12_router.put("/entity/{entity_type}/{entity_id}")
async def remap_update_entity(
    entity_type: str,
    entity_id: UUID,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    x_lognex_webhook_disable: Annotated[
        str | None, Header(alias="X-Lognex-WebHook-Disable")
    ] = None,
) -> Response:
    _require_remap_scope(auth, entity_type, "write")
    rl_headers = await check_rate_limit_db(request, auth)
    disable_webhooks = (x_lognex_webhook_disable or "").lower() == "true"
    raw_body = await request.body()
    if len(raw_body) > MAX_BODY_BYTES:
        return remap_error_response(
            status.HTTP_413_CONTENT_TOO_LARGE,
            "Request body exceeds 20 MB limit",
            code=1070,
            headers=rl_headers,
        )
    raw = cast("dict[str, Any]", orjson.loads(raw_body))
    pool = request.app.state.db_pool
    base_url = get_settings().base_url
    tz_name = await _get_tenant_tz(pool, auth.tenant_id)

    if (
        entity_type
        not in (
            "product",
            "variant",
            "bundle",
            "service",
            "counterparty",
            "store",
            "organization",
        )
        and entity_type not in DOC_TYPES
    ):
        return remap_error_response(
            status.HTTP_404_NOT_FOUND, f"Unknown entity type: {entity_type}", code=1001
        )

    async with tenant_tx(pool, auth.tenant_id) as conn:
        out = await _update_single_remap_entity_in_tx(
            conn,
            auth,
            entity_type,
            entity_id,
            raw,
            base_url=base_url,
            tz_name=tz_name,
            disable_webhooks=disable_webhooks,
        )
        if out is None:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND, "Not found", code=1021, headers=rl_headers
            )
        await enqueue_webhook_deliveries(
            conn,
            tenant_id=auth.tenant_id,
            entity_type=entity_type,
            entity_id=entity_id,
            action="UPDATE",
            payload=out,
            disable_webhooks=disable_webhooks,
        )
    return remap_json_response(
        mask_cost_fields(out, can_view_cost=auth.can_view_cost),
        headers=rl_headers,
    )


@remap12_router.delete("/entity/{entity_type}/{entity_id}")
async def remap_delete_entity(
    entity_type: str,
    entity_id: UUID,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    x_lognex_webhook_disable: Annotated[
        str | None, Header(alias="X-Lognex-WebHook-Disable")
    ] = None,
) -> Response:
    _require_remap_scope(auth, entity_type, "delete")
    rl_headers = await check_rate_limit_db(request, auth)
    disable_webhooks = (x_lognex_webhook_disable or "").lower() == "true"
    pool = request.app.state.db_pool
    if entity_type in DOC_TYPES:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            existing_doc = await docs_service.get_document_by_id(conn, auth.tenant_id, entity_id)
            if existing_doc is None or existing_doc.doc_type != entity_type:
                return remap_error_response(
                    status.HTTP_404_NOT_FOUND, "Not found", code=1021, headers=rl_headers
                )
            if auth.actor_id is not None:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=existing_doc.warehouse_id,
                    entity_department_id=existing_doc.department_id,
                    shared=existing_doc.shared,
                )
            ok = await delete_document_in_tx(
                conn, auth.tenant_id, entity_id, disable_webhooks=disable_webhooks
            )
            if not ok:
                return remap_error_response(
                    status.HTTP_404_NOT_FOUND, "Not found", code=1021, headers=rl_headers
                )
            await enqueue_webhook_deliveries(
                conn,
                tenant_id=auth.tenant_id,
                entity_type=entity_type,
                entity_id=entity_id,
                action="DELETE",
                payload={"id": str(entity_id)},
                disable_webhooks=disable_webhooks,
            )
        return Response(status_code=status.HTTP_200_OK, headers=rl_headers)
    return remap_error_response(
        status.HTTP_404_NOT_FOUND, f"Unsupported delete for {entity_type}", code=1001
    )


@remap12_router.post("/entity/{entity_type}/{entity_id}/export")
async def remap_export_document(
    entity_type: str,
    entity_id: UUID,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    embeddedtemplate: Annotated[str, Query()] = "upd",
    format: Annotated[str | None, Query()] = None,
) -> Response:
    _require_remap_scope(auth, entity_type, "read")
    rl_headers = await check_rate_limit_db(request, auth)
    if entity_type not in DOC_TYPES:
        return remap_error_response(
            status.HTTP_404_NOT_FOUND,
            f"Export unsupported for {entity_type}",
            code=1001,
            headers=rl_headers,
        )
    pool = request.app.state.db_pool
    doc = await get_document(pool, auth.tenant_id, entity_id)
    if doc is None or doc.doc_type != entity_type:
        return remap_error_response(
            status.HTTP_404_NOT_FOUND, "Not found", code=1021, headers=rl_headers
        )
    async with tenant_tx(pool, auth.tenant_id) as conn:
        if auth.actor_id is not None:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=doc.warehouse_id,
                entity_department_id=doc.department_id,
                shared=doc.shared,
            )
        enriched_doc = await enrich_document_for_print(
            conn, auth.tenant_id, doc.model_dump(mode="json")
        )
    if embeddedtemplate == "upd503_xml" or format == "upd503_xml":
        xml_filename, xml_bytes = export_upd_503_xml(enriched_doc, can_view_cost=auth.can_view_cost)
        safe_xml = re.sub(r"[^a-zA-Z0-9._-]", "_", xml_filename)
        return Response(
            content=xml_bytes,
            media_type="application/xml",
            headers={
                **rl_headers,
                "Content-Disposition": f'attachment; filename="{safe_xml}"',
            },
        )
    pdf_bytes = render_document_pdf_bytes(
        embeddedtemplate,
        enriched_doc,
        can_view_cost=auth.can_view_cost,
    )
    safe_template = re.sub(r"[^a-zA-Z0-9._-]", "_", embeddedtemplate)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            **rl_headers,
            "Content-Disposition": f'attachment; filename="{safe_template}.pdf"',
        },
    )


@remap12_router.get("/entity/{entity_type}/{entity_id}/{attach_kind}")
async def remap_list_entity_attachments(
    entity_type: str,
    entity_id: UUID,
    attach_kind: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
) -> Response:
    if attach_kind not in ("images", "files"):
        return remap_error_response(status.HTTP_404_NOT_FOUND, "Not found", code=1001)
    _require_remap_scope(auth, entity_type, "read")
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    base_url = str(request.base_url).rstrip("/")
    db_entity_type = (
        "document"
        if entity_type in DOC_TYPES
        else (
            "assortment"
            if entity_type in ("product", "service", "bundle", "variant")
            else entity_type
        )
    )
    kind_filter = "image" if attach_kind == "images" else None
    items = await list_entity_files(
        pool, auth.tenant_id, entity_type=db_entity_type, entity_id=entity_id, kind=kind_filter
    )
    rows: list[dict[str, Any]] = []
    for it in items:
        row_obj: dict[str, Any] = {
            "meta": make_meta(base_url, f"{entity_type}/{entity_id}/{attach_kind}", it.id),
            "title": it.filename,
            "filename": it.filename,
            "size": it.size_bytes,
            "updated": it.created_at.isoformat(),
        }
        if attach_kind == "images":
            row_obj["miniature"] = {
                "href": f"{base_url}/api/remap/1.2/download/{it.id}",
                "mediaType": it.content_type,
            }
        else:
            row_obj["downloadHref"] = f"{base_url}/api/remap/1.2/download/{it.id}"
        rows.append(row_obj)
    return remap_json_response(
        {
            "meta": build_meta_array(
                base_url,
                f"{entity_type}/{entity_id}/{attach_kind}",
                size=len(rows),
                limit=100,
                offset=0,
            ),
            "rows": rows,
        },
        headers=rl_headers,
    )


@remap12_router.post("/entity/{entity_type}/{entity_id}/{attach_kind}")
async def remap_upload_entity_attachment(
    entity_type: str,
    entity_id: UUID,
    attach_kind: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
) -> Response:
    if attach_kind not in ("images", "files"):
        return remap_error_response(status.HTTP_404_NOT_FOUND, "Not found", code=1001)
    _require_remap_scope(auth, entity_type, "write")
    rl_headers = await check_rate_limit_db(request, auth)
    payload = orjson.loads(await request.body())
    pool = request.app.state.db_pool
    base_url = str(request.base_url).rstrip("/")
    db_entity_type = (
        "document"
        if entity_type in DOC_TYPES
        else (
            "assortment"
            if entity_type in ("product", "service", "bundle", "variant")
            else entity_type
        )
    )
    saved = await save_entity_file(
        pool,
        auth.tenant_id,
        entity_type=db_entity_type,
        entity_id=entity_id,
        payload=EntityFileCreate(
            filename=str(payload.get("filename") or payload.get("title") or "file.bin"),
            content_type=str(payload.get("contentType") or "application/octet-stream"),
            content_b64=str(payload.get("content") or payload.get("content_b64") or ""),
            kind="image" if attach_kind == "images" else "file",
        ),
    )
    return remap_json_response(
        {
            "meta": make_meta(base_url, f"{entity_type}/{entity_id}/{attach_kind}", saved.id),
            "title": saved.filename,
            "filename": saved.filename,
            "size": saved.size_bytes,
        },
        headers=rl_headers,
    )


@remap12_router.post("/entity/{entity_type}/delete")
async def remap_bulk_delete_entities(
    entity_type: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    x_lognex_webhook_disable: Annotated[
        str | None, Header(alias="X-Lognex-WebHook-Disable")
    ] = None,
) -> Response:
    _require_remap_scope(auth, entity_type, "delete")
    rl_headers = await check_rate_limit_db(request, auth)
    disable_webhooks = (x_lognex_webhook_disable or "").lower() == "true"
    if entity_type not in DOC_TYPES:
        return remap_error_response(
            status.HTTP_404_NOT_FOUND,
            f"Unsupported bulk delete for {entity_type}",
            code=1001,
            headers=rl_headers,
        )
    raw_body = await request.body()
    if len(raw_body) > MAX_BODY_BYTES:
        return remap_error_response(
            status.HTTP_413_CONTENT_TOO_LARGE,
            "Request body exceeds 20 MB limit",
            code=1070,
            headers=rl_headers,
        )
    payload: Any = orjson.loads(raw_body)
    if not isinstance(payload, list):
        return remap_error_response(
            status.HTTP_400_BAD_REQUEST, "Expected JSON array", code=1005, headers=rl_headers
        )
    items_list = cast("list[dict[str, Any]]", payload)
    if len(items_list) > MAX_BULK_ITEMS:
        return remap_error_response(
            status.HTTP_400_BAD_REQUEST,
            f"Bulk array exceeds maximum of {MAX_BULK_ITEMS} items",
            code=1071,
            headers=rl_headers,
        )
    pool = request.app.state.db_pool
    out: list[dict[str, Any]] = []
    for item in items_list:
        try:
            eid = ref_to_uuid(RemapRef.model_validate(item))
            if eid is None:
                raise BormoSkladError("Missing meta.href UUID", code=1033)
            async with tenant_tx(pool, auth.tenant_id) as conn:
                existing_doc = await docs_service.get_document_by_id(conn, auth.tenant_id, eid)
                if existing_doc is None or existing_doc.doc_type != entity_type:
                    out.append({"errors": [{"error": "Not found", "code": 1021}]})
                    continue
                if auth.actor_id is not None:
                    await check_employee_abac(
                        conn,
                        tenant_id=auth.tenant_id,
                        employee_id=auth.actor_id,
                        warehouse_id=existing_doc.warehouse_id,
                        entity_department_id=existing_doc.department_id,
                        shared=existing_doc.shared,
                    )
                ok = await delete_document_in_tx(
                    conn, auth.tenant_id, eid, disable_webhooks=disable_webhooks
                )
                if not ok:
                    out.append({"errors": [{"error": "Not found", "code": 1021}]})
                    continue
                await enqueue_webhook_deliveries(
                    conn,
                    tenant_id=auth.tenant_id,
                    entity_type=entity_type,
                    entity_id=eid,
                    action="DELETE",
                    payload={"id": str(eid)},
                    disable_webhooks=disable_webhooks,
                )
            out.append({"info": f"Entity {eid} deleted"})
        except BormoSkladError as exc:
            out.append({"errors": [{"error": exc.message, "code": exc.code}]})
        except Exception:
            out.append({"errors": [{"error": "Invalid delete item", "code": 1000}]})
    return remap_json_response(out, headers=rl_headers)
