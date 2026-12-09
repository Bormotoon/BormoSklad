"""/api/v2/finance router: payment articles, payments, counterparty balances, Cashflow, P&L."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse

from bormosklad.api.v2.deps import AuthDep, DbPoolDep, mask_v2_payload, require_scope
from bormosklad.core.db import fetch_all_sa, tenant_tx
from bormosklad.modules.finance.schemas import (
    CashflowReport,
    CounterpartyBalanceRead,
    PaymentArticleCreate,
    PaymentArticleRead,
    PaymentCreate,
    PaymentRead,
    PnlReport,
)
from bormosklad.modules.finance.service import (
    create_payment,
    create_payment_article,
    get_cashflow_report,
    get_pnl_report,
    list_counterparty_balances,
    list_payments,
)
from bormosklad.modules.finance.tables import payment_articles_table
from bormosklad.modules.iam.rbac import check_employee_abac
from bormosklad.modules.reporting.olap import build_olap_profit_mart

router = APIRouter(prefix="/finance", tags=["finance"])
reporting_router = APIRouter(prefix="/reporting", tags=["reporting"])


@router.post(
    "/articles",
    response_model=PaymentArticleRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("finance:write"))],
)
async def api_create_payment_article(
    payload: PaymentArticleCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> PaymentArticleRead:
    return await create_payment_article(pool, auth.tenant_id, payload)


@router.get(
    "/articles",
    response_model=list[PaymentArticleRead],
    dependencies=[Depends(require_scope("finance:read"))],
)
async def api_list_payment_articles(
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[PaymentArticleRead]:
    import sqlalchemy as sa

    async with tenant_tx(pool, auth.tenant_id) as conn:
        stmt = (
            sa.select(payment_articles_table)
            .where(payment_articles_table.c.tenant_id == auth.tenant_id)
            .order_by(payment_articles_table.c.name)
        )
        return [PaymentArticleRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]


@router.get(
    "/payments",
    response_model=list[PaymentRead],
    dependencies=[Depends(require_scope("finance:read"))],
)
async def api_list_payments(
    pool: DbPoolDep,
    auth: AuthDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[PaymentRead]:
    return await list_payments(pool, auth.tenant_id, limit=limit, offset=offset)


@router.post(
    "/payments",
    response_model=PaymentRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("finance:write"))],
)
async def api_create_payment(
    payload: PaymentCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> PaymentRead:
    return await create_payment(pool, auth.tenant_id, payload)


@router.get(
    "/balances",
    response_model=list[CounterpartyBalanceRead],
    dependencies=[Depends(require_scope("finance:read"))],
)
async def api_list_counterparty_balances(
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[CounterpartyBalanceRead]:
    return await list_counterparty_balances(pool, auth.tenant_id)


@router.get(
    "/cashflow",
    response_model=CashflowReport,
    dependencies=[Depends(require_scope("finance:read"))],
)
async def api_cashflow_report(
    pool: DbPoolDep,
    auth: AuthDep,
    from_dt: Annotated[datetime | None, Query()] = None,
    to_dt: Annotated[datetime | None, Query()] = None,
) -> CashflowReport:
    end = to_dt or datetime.now(UTC)
    start = from_dt or (end - timedelta(days=30))
    return await get_cashflow_report(pool, auth.tenant_id, start, end)


@router.get(
    "/pnl",
    response_model=PnlReport,
    dependencies=[Depends(require_scope("finance:read"))],
)
async def api_pnl_report(
    pool: DbPoolDep,
    auth: AuthDep,
    from_dt: Annotated[datetime | None, Query()] = None,
    to_dt: Annotated[datetime | None, Query()] = None,
) -> PnlReport | JSONResponse:
    end = to_dt or datetime.now(UTC)
    start = from_dt or (end - timedelta(days=30))
    rep = await get_pnl_report(pool, auth.tenant_id, start, end)
    if not auth.can_view_cost:
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"revenue_minor": rep.revenue_minor, "expenses_minor": rep.expenses_minor},
        )
    return mask_v2_payload(rep, can_view_cost=True)


@reporting_router.get(
    "/olap/profit",
    dependencies=[Depends(require_scope("finance:read"))],
)
async def api_olap_profit(
    pool: DbPoolDep,
    auth: AuthDep,
    from_dt: Annotated[datetime | None, Query()] = None,
    to_dt: Annotated[datetime | None, Query()] = None,
) -> list[dict[str, Any]]:
    allowed_wh: list[UUID] | None = None
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            emp = await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
            )
            if emp.allowed_warehouse_ids:
                allowed_wh = emp.allowed_warehouse_ids
    end = to_dt or datetime.now(UTC)
    start = from_dt or (end - timedelta(days=30))
    rows = await build_olap_profit_mart(
        pool,
        auth.tenant_id,
        start,
        end,
        allowed_warehouse_ids=allowed_wh,
    )
    if not auth.can_view_cost:
        return [
            {
                "month": r["month"],
                "assortment_id": r["assortment_id"],
                "total_qty": r["total_qty"],
                "revenue_minor": r["revenue_minor"],
            }
            for r in rows
        ]
    return rows
