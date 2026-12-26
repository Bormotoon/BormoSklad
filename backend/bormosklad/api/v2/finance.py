"""/api/v2/finance router: payment articles, payments, counterparty balances, Cashflow, P&L."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, status
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from psycopg.rows import dict_row
from pydantic import BaseModel

from bormosklad.api.v2.deps import AuthDep, DbPoolDep, mask_v2_payload, require_scope
from bormosklad.core.db import fetch_all_sa, tenant_tx
from bormosklad.modules.finance.bank_exchange import (
    BankImportResult,
    export_bank_payment_orders,
    import_bank_statement_in_tx,
)
from bormosklad.modules.finance.schemas import (
    CashflowReport,
    CounterpartyBalanceRead,
    PaymentArticleCreate,
    PaymentArticleRead,
    PaymentCreate,
    PaymentRead,
    PaymentUpdate,
    PnlReport,
)
from bormosklad.modules.finance.service import (
    create_payment,
    create_payment_article,
    delete_payment,
    get_cashflow_report,
    get_pnl_report,
    list_counterparty_balances,
    list_payments,
    update_payment,
)
from bormosklad.modules.finance.tables import payment_articles_table
from bormosklad.modules.iam.rbac import check_employee_abac
from bormosklad.modules.reporting.olap import build_olap_profit_mart
from bormosklad.modules.reporting.schemas import (
    CounterpartySettlementRow,
    ProfitReportRow,
    TurnoverReportRow,
)
from bormosklad.modules.reporting.service import (
    AbcXyzRow,
    get_abc_xyz_forecast_report,
    get_counterparty_settlements_report,
    get_profitability_report,
    get_turnover_report,
)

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


@router.put(
    "/payments/{payment_id}",
    response_model=PaymentRead,
    dependencies=[Depends(require_scope("finance:write"))],
)
async def api_update_payment(
    payment_id: UUID,
    payload: PaymentUpdate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> PaymentRead | JSONResponse:
    updated = await update_payment(pool, auth.tenant_id, payment_id, payload)
    if updated is None:
        return JSONResponse({"detail": "Payment not found"}, status_code=status.HTTP_404_NOT_FOUND)
    return updated


@router.delete(
    "/payments/{payment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    dependencies=[Depends(require_scope("finance:write"))],
)
async def api_delete_payment(
    payment_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> Response:
    ok = await delete_payment(pool, auth.tenant_id, payment_id)
    if not ok:
        return JSONResponse({"detail": "Payment not found"}, status_code=status.HTTP_404_NOT_FOUND)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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


async def _resolve_allowed_wh(pool: DbPoolDep, auth: AuthDep) -> list[UUID] | None:
    if auth.actor_id is None:
        return None
    async with tenant_tx(pool, auth.tenant_id) as conn:
        emp = await check_employee_abac(
            conn,
            tenant_id=auth.tenant_id,
            employee_id=auth.actor_id,
        )
        return emp.allowed_warehouse_ids or None


@reporting_router.get(
    "/profitability",
    response_model=list[ProfitReportRow],
    dependencies=[Depends(require_scope("reporting:read"))],
)
async def api_reporting_profitability(
    pool: DbPoolDep,
    auth: AuthDep,
    from_dt: Annotated[datetime | None, Query()] = None,
    to_dt: Annotated[datetime | None, Query()] = None,
    group_by: Annotated[str, Query()] = "product",
) -> list[ProfitReportRow]:
    allowed_wh = await _resolve_allowed_wh(pool, auth)
    end = to_dt or datetime.now(UTC)
    start = from_dt or (end - timedelta(days=30))
    return await get_profitability_report(
        pool,
        auth.tenant_id,
        start,
        end,
        group_by=group_by,
        can_view_cost=auth.can_view_cost,
        allowed_warehouse_ids=allowed_wh,
    )


@reporting_router.get(
    "/turnover",
    response_model=list[TurnoverReportRow],
    dependencies=[Depends(require_scope("reporting:read"))],
)
async def api_reporting_turnover(
    pool: DbPoolDep,
    auth: AuthDep,
    from_dt: Annotated[datetime | None, Query()] = None,
    to_dt: Annotated[datetime | None, Query()] = None,
) -> list[TurnoverReportRow]:
    allowed_wh = await _resolve_allowed_wh(pool, auth)
    end = to_dt or datetime.now(UTC)
    start = from_dt or (end - timedelta(days=30))
    return await get_turnover_report(
        pool,
        auth.tenant_id,
        start,
        end,
        allowed_warehouse_ids=allowed_wh,
        can_view_cost=auth.can_view_cost,
    )


@reporting_router.get(
    "/settlements",
    response_model=list[CounterpartySettlementRow],
    dependencies=[Depends(require_scope("reporting:read"))],
)
async def api_reporting_settlements(
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[CounterpartySettlementRow]:
    return await get_counterparty_settlements_report(pool, auth.tenant_id)


class BankExchangeImportRequest(BaseModel):
    content: str
    organization_id: UUID | None = None


@router.post(
    "/bank-exchange/import",
    response_model=BankImportResult,
    dependencies=[Depends(require_scope("finance:write"))],
)
async def api_import_bank_exchange(
    pool: DbPoolDep,
    auth: AuthDep,
    payload: Annotated[BankExchangeImportRequest, Body()],
) -> BankImportResult:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        return await import_bank_statement_in_tx(
            conn,
            auth.tenant_id,
            payload.content,
            organization_id=payload.organization_id,
        )


@router.get(
    "/bank-exchange/export",
    dependencies=[Depends(require_scope("finance:read"))],
)
async def api_export_bank_exchange(
    pool: DbPoolDep,
    auth: AuthDep,
    encoding: Annotated[str, Query()] = "utf-8",
) -> PlainTextResponse:
    async with tenant_tx(pool, auth.tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, doc_type, doc_number, moment, counterparty_id, amount_minor, purpose
            FROM finance_ledger
            WHERE tenant_id = %s AND doc_type = 'paymentout' AND is_active = TRUE
            ORDER BY moment DESC
            LIMIT 500
            """,
            (auth.tenant_id,),
        )
        payments = list(await cur.fetchall())
        await cur.execute(
            "SELECT id, name, inn, kpp FROM organizations "
            "WHERE tenant_id = %s AND archived = FALSE ORDER BY updated_at ASC LIMIT 1",
            (auth.tenant_id,),
        )
        org = dict(await cur.fetchone() or {})
        cp_ids = [
            UUID(str(p["counterparty_id"]))
            for p in payments
            if p.get("counterparty_id") is not None
        ]
        cps_by_id: dict[UUID, dict[str, Any]] = {}
        if cp_ids:
            await cur.execute(
                "SELECT id, name, inn, kpp FROM counterparties "
                "WHERE tenant_id = %s AND id = ANY(%s)",
                (auth.tenant_id, cp_ids),
            )
            for row in await cur.fetchall():
                cps_by_id[UUID(str(row["id"]))] = dict(row)
    text = export_bank_payment_orders(payments, org, cps_by_id, encoding=encoding)
    return PlainTextResponse(
        content=text,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="1c_to_kl.txt"'},
    )


@reporting_router.get(
    "/abc-xyz",
    response_model=list[AbcXyzRow],
    dependencies=[Depends(require_scope("finance:read"))],
)
async def api_abc_xyz_report(
    pool: DbPoolDep,
    auth: AuthDep,
    from_dt: Annotated[datetime | None, Query()] = None,
    to_dt: Annotated[datetime | None, Query()] = None,
) -> list[AbcXyzRow]:
    end = to_dt or datetime.now(UTC)
    start = from_dt or (end - timedelta(days=30))
    return await get_abc_xyz_forecast_report(pool, auth.tenant_id, start, end)
