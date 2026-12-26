"""Remap 1.2 management report endpoints (/api/remap/1.2/report/...)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response

from bormosklad.api.auth import AuthContext
from bormosklad.api.remap12.router import check_rate_limit_db, get_remap_auth
from bormosklad.api.remap12.serializers import (
    mask_cost_fields,
    minor_to_kopeks,
    remap_json_response,
)
from bormosklad.api.v2.deps import has_scope
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError, PermissionDeniedError
from bormosklad.modules.iam.rbac import check_employee_abac
from bormosklad.modules.reporting.service import (
    get_counterparty_settlements_report,
    get_profitability_report,
    get_stock_report,
    get_turnover_report,
)

reports_router = APIRouter(prefix="/report", tags=["remap1.2-reports"])


def _parse_dt_in_tz(raw: str, tz_name: str = "UTC") -> datetime:
    from zoneinfo import ZoneInfo

    dt = datetime.fromisoformat(raw.replace(" ", "T"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ZoneInfo(tz_name)).astimezone(UTC)
    return dt.astimezone(UTC)


def parse_range(
    moment_from: str | None,
    moment_to: str | None,
    *,
    tz_name: str = "UTC",
) -> tuple[datetime, datetime]:
    now = datetime.now(UTC)
    dt_to = _parse_dt_in_tz(moment_to, tz_name) if moment_to else now
    dt_from = _parse_dt_in_tz(moment_from, tz_name) if moment_from else dt_to - timedelta(days=30)
    return dt_from, dt_to


_parse_range = parse_range


def _require_reporting_scope(auth: AuthContext) -> None:
    if not has_scope(auth, "reporting:read"):
        raise PermissionDeniedError("Missing required scope: reporting:read")


async def _get_allowed_warehouses(
    pool: object, auth: AuthContext, warehouse_id: UUID | None = None
) -> list[UUID] | None:
    if auth.actor_id is None:
        return None
    from typing import cast

    async with tenant_tx(cast("Any", pool), auth.tenant_id) as conn:
        emp = await check_employee_abac(
            conn,
            tenant_id=auth.tenant_id,
            employee_id=auth.actor_id,
            warehouse_id=warehouse_id,
        )
        return emp.allowed_warehouse_ids or None


@reports_router.get("/stock/all")
async def report_stock_all(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    group_by: Annotated[str | None, Query(alias="groupBy")] = None,
) -> Response:
    _require_reporting_scope(auth)
    if group_by is not None and group_by not in ("product", "variant", "consignment"):
        raise BormoSkladError(f"Unsupported groupBy value: {group_by}", code=1005)
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    allowed_wh = await _get_allowed_warehouses(pool, auth)
    rows = await get_stock_report(pool, auth.tenant_id, can_view_cost=auth.can_view_cost)
    if allowed_wh is not None:
        allowed_set = set(allowed_wh)
        rows = [r for r in rows if r.warehouse_id in allowed_set]
    agg: dict[UUID, dict[str, Any]] = {}
    for r in rows:
        cur_agg = agg.get(r.assortment_id)
        if cur_agg is None:
            agg[r.assortment_id] = {
                "assortmentId": str(r.assortment_id),
                "name": r.assortment_name,
                "stock": r.stock_qty,
                "reserve": r.reserve_qty,
                "inTransit": r.intransit_qty,
                "quantity": r.available_qty,
                "stockDays": r.avg_age_days,
                "cost_minor": r.total_cost_minor if r.total_cost_minor is not None else 0,
                "has_cost": r.total_cost_minor is not None,
            }
        else:
            cur_agg["stock"] = cur_agg["stock"] + r.stock_qty
            cur_agg["reserve"] = cur_agg["reserve"] + r.reserve_qty
            cur_agg["inTransit"] = cur_agg["inTransit"] + r.intransit_qty
            cur_agg["quantity"] = cur_agg["quantity"] + r.available_qty
            cur_agg["stockDays"] = max(cur_agg["stockDays"], r.avg_age_days)
            if r.total_cost_minor is not None:
                cur_agg["cost_minor"] = int(cur_agg["cost_minor"]) + int(r.total_cost_minor)
                cur_agg["has_cost"] = True
    out = [
        {
            "assortmentId": item["assortmentId"],
            "name": item["name"],
            "stock": item["stock"],
            "reserve": item["reserve"],
            "inTransit": item["inTransit"],
            "quantity": item["quantity"],
            "stockDays": item["stockDays"],
            **(
                {"cost": minor_to_kopeks(int(item["cost_minor"]))}
                if auth.can_view_cost and item["has_cost"]
                else {}
            ),
        }
        for item in agg.values()
    ]
    return remap_json_response(
        {"rows": mask_cost_fields(out, can_view_cost=auth.can_view_cost)},
        headers=rl_headers,
    )


@reports_router.get("/stock/bystore")
async def report_stock_bystore(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    store_id: Annotated[UUID | None, Query()] = None,
) -> Response:
    _require_reporting_scope(auth)
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    allowed_wh = await _get_allowed_warehouses(pool, auth, warehouse_id=store_id)
    rows = await get_stock_report(
        pool, auth.tenant_id, warehouse_id=store_id, can_view_cost=auth.can_view_cost
    )
    if allowed_wh is not None:
        allowed_set = set(allowed_wh)
        rows = [r for r in rows if r.warehouse_id in allowed_set]
    out = [
        {
            "storeId": str(r.warehouse_id),
            "assortmentId": str(r.assortment_id),
            "name": r.assortment_name,
            "stock": r.stock_qty,
            "reserve": r.reserve_qty,
            "inTransit": r.intransit_qty,
            "quantity": r.available_qty,
            "stockDays": r.avg_age_days,
            **(
                {"cost": minor_to_kopeks(r.total_cost_minor)}
                if auth.can_view_cost and r.total_cost_minor is not None
                else {}
            ),
        }
        for r in rows
    ]
    return remap_json_response(
        {"rows": mask_cost_fields(out, can_view_cost=auth.can_view_cost)},
        headers=rl_headers,
    )


@reports_router.get("/turnover/all")
async def report_turnover_all(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    moment_from: Annotated[str | None, Query(alias="momentFrom")] = None,
    moment_to: Annotated[str | None, Query(alias="momentTo")] = None,
) -> Response:
    _require_reporting_scope(auth)
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    allowed_wh = await _get_allowed_warehouses(pool, auth)
    from bormosklad.api.remap12.router import get_tenant_tz

    tz_name = await get_tenant_tz(pool, auth.tenant_id)
    dt_from, dt_to = _parse_range(moment_from, moment_to, tz_name=tz_name)
    rows = await get_turnover_report(
        pool,
        auth.tenant_id,
        dt_from,
        dt_to,
        allowed_warehouse_ids=allowed_wh,
        can_view_cost=auth.can_view_cost,
    )
    out = [
        {
            "assortmentId": str(r.assortment_id),
            "name": r.assortment_name,
            "incomeQuantity": r.inward_qty,
            "outcomeQuantity": r.outward_qty,
        }
        for r in rows
    ]
    return remap_json_response({"rows": out}, headers=rl_headers)


@reports_router.get("/profit/{group_by}")
async def report_profit(
    group_by: str,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    moment_from: Annotated[str | None, Query(alias="momentFrom")] = None,
    moment_to: Annotated[str | None, Query(alias="momentTo")] = None,
) -> Response:
    _require_reporting_scope(auth)
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    allowed_wh = await _get_allowed_warehouses(pool, auth)
    from bormosklad.api.remap12.router import get_tenant_tz

    tz_name = await get_tenant_tz(pool, auth.tenant_id)
    dt_from, dt_to = _parse_range(moment_from, moment_to, tz_name=tz_name)
    group_map = {
        "byproduct": "product",
        "byemployee": "employee",
        "bycounterparty": "counterparty",
    }
    mode = group_map.get(group_by)
    if mode is None:
        from fastapi import HTTPException, status

        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown profitability report group_by: {group_by}",
        )
    rows = await get_profitability_report(
        pool,
        auth.tenant_id,
        dt_from,
        dt_to,
        group_by=mode,
        can_view_cost=auth.can_view_cost,
        allowed_warehouse_ids=allowed_wh,
    )
    out = [
        {
            "id": str(r.group_id) if r.group_id else None,
            "name": r.group_name,
            "sellSum": minor_to_kopeks(r.revenue_minor),
            **(
                {
                    "sellCost": minor_to_kopeks(r.cogs_minor or 0),
                    "profit": minor_to_kopeks(r.profit_minor or 0),
                    "margin": r.margin_bps,
                }
                if auth.can_view_cost
                else {}
            ),
        }
        for r in rows
    ]
    return remap_json_response(
        {"rows": mask_cost_fields(out, can_view_cost=auth.can_view_cost)},
        headers=rl_headers,
    )


@reports_router.get("/counterparty")
async def report_counterparty_settlements(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
) -> Response:
    _require_reporting_scope(auth)
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    await _get_allowed_warehouses(pool, auth)
    rows = await get_counterparty_settlements_report(pool, auth.tenant_id)
    return remap_json_response(
        {
            "rows": [
                {
                    "counterpartyId": str(r.counterparty_id),
                    "counterpartyName": r.counterparty_name,
                    "demandsSum": minor_to_kopeks(r.demands_minor),
                    "suppliesSum": minor_to_kopeks(r.supplies_minor),
                    "incomingPaymentsSum": minor_to_kopeks(r.payments_in_minor),
                    "outgoingPaymentsSum": minor_to_kopeks(r.payments_out_minor),
                    "balance": minor_to_kopeks(r.balance_minor),
                }
                for r in rows
            ]
        },
        headers=rl_headers,
    )
