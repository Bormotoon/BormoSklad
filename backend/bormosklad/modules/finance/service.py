"""Finance service: payments, counterparty settlements, Cashflow (DDS), and P&L."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from psycopg.rows import dict_row

from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.finance.schemas import (
    CashflowReport,
    CounterpartyBalanceRead,
    PaymentArticleCreate,
    PaymentArticleRead,
    PaymentCreate,
    PaymentRead,
    PnlReport,
)
from bormosklad.modules.finance.tables import (
    counterparty_balances_table,
    finance_ledger_table,
    payment_articles_table,
)

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


async def create_payment_article(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: PaymentArticleCreate,
) -> PaymentArticleRead:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(payment_articles_table)
            .values(
                id=uuid7(),
                tenant_id=tenant_id,
                name=payload.name,
                kind=payload.kind,
                archived=False,
            )
            .returning(*payment_articles_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
        assert row is not None
        return PaymentArticleRead.model_validate(row)


async def create_payment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: PaymentCreate,
) -> PaymentRead:
    direction = 1 if payload.doc_type in ("paymentin", "cashin") else -1
    now = datetime.now(UTC)

    async with tenant_tx(pool, tenant_id) as conn:
        if payload.sync_id is not None:
            existing_stmt = sa.select(finance_ledger_table).where(
                finance_ledger_table.c.tenant_id == tenant_id,
                finance_ledger_table.c.doc_type == payload.doc_type,
                finance_ledger_table.c.sync_id == payload.sync_id,
            )
            existing = await fetch_one_sa(conn, existing_stmt)
            if existing is not None:
                return PaymentRead.model_validate(existing)

        stmt = (
            sa.insert(finance_ledger_table)
            .values(
                id=uuid7(),
                tenant_id=tenant_id,
                doc_type=payload.doc_type,
                doc_number=payload.doc_number,
                moment=payload.moment or now,
                applicable=payload.applicable,
                organization_id=payload.organization_id,
                counterparty_id=payload.counterparty_id,
                contract_id=payload.contract_id,
                article_id=payload.article_id,
                linked_doc_id=payload.linked_doc_id,
                amount_minor=payload.amount_minor,
                direction=direction,
                purpose=payload.purpose,
                sync_id=payload.sync_id,
                is_active=True,
                created_at=now,
            )
            .returning(*finance_ledger_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
        assert row is not None

        if payload.applicable and payload.counterparty_id is not None:
            delta = payload.amount_minor * direction
            await conn.execute(
                """
                INSERT INTO counterparty_balances (
                    tenant_id, counterparty_id, balance_minor, updated_at
                )
                VALUES (%s, %s, %s, NOW())
                ON CONFLICT (tenant_id, counterparty_id) DO UPDATE
                SET balance_minor = counterparty_balances.balance_minor + EXCLUDED.balance_minor,
                    updated_at = NOW()
                """,
                (tenant_id, payload.counterparty_id, delta),
            )

        return PaymentRead.model_validate(row)


async def list_counterparty_balances(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> list[CounterpartyBalanceRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.select(counterparty_balances_table)
            .where(counterparty_balances_table.c.tenant_id == tenant_id)
            .order_by(counterparty_balances_table.c.counterparty_id)
        )
        return [CounterpartyBalanceRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]


async def get_cashflow_report(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    from_dt: datetime,
    to_dt: datetime,
) -> CashflowReport:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN direction = 1 THEN amount_minor ELSE 0 END), 0) AS inflow,
                COALESCE(SUM(CASE WHEN direction = -1 THEN amount_minor ELSE 0 END), 0) AS outflow
            FROM finance_ledger
            WHERE tenant_id = %s
              AND is_active = TRUE
              AND applicable = TRUE
              AND moment >= %s
              AND moment <= %s
            """,
            (tenant_id, from_dt, to_dt),
        )
        row = await cur.fetchone()
    inflow = int(row["inflow"]) if row else 0
    outflow = int(row["outflow"]) if row else 0
    return CashflowReport(
        inflow_minor=MinorMoney(inflow),
        outflow_minor=MinorMoney(outflow),
        net_cashflow_minor=MinorMoney(inflow - outflow),
    )


async def get_pnl_report(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    from_dt: datetime,
    to_dt: datetime,
) -> PnlReport:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT
                COALESCE(SUM(
                    CASE WHEN d.doc_type IN ('demand', 'retaildemand') THEN d.sum_minor
                         WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn') THEN -d.sum_minor
                         ELSE 0 END
                ), 0) AS revenue,
                COALESCE((
                    SELECT SUM(
                        CASE WHEN d2.doc_type IN ('demand', 'retaildemand')
                             THEN dl.computed_cost_minor
                             WHEN d2.doc_type IN ('salesreturn', 'retailsalesreturn')
                             THEN -dl.computed_cost_minor
                             ELSE 0 END
                    )
                    FROM documents AS d2
                    JOIN document_lines AS dl
                      ON dl.tenant_id = d2.tenant_id AND dl.document_id = d2.id
                    WHERE d2.tenant_id = %s
                      AND d2.applicable = TRUE
                      AND d2.deleted_at IS NULL
                      AND d2.moment >= %s
                      AND d2.moment <= %s
                ), 0) AS cogs
            FROM documents AS d
            WHERE d.tenant_id = %s
              AND d.applicable = TRUE
              AND d.deleted_at IS NULL
              AND d.moment >= %s
              AND d.moment <= %s
            """,
            (tenant_id, from_dt, to_dt, tenant_id, from_dt, to_dt),
        )
        doc_row = await cur.fetchone()

        await cur.execute(
            """
            SELECT COALESCE(SUM(amount_minor), 0) AS expenses
            FROM finance_ledger
            WHERE tenant_id = %s
              AND is_active = TRUE
              AND applicable = TRUE
              AND direction = -1
              AND moment >= %s
              AND moment <= %s
            """,
            (tenant_id, from_dt, to_dt),
        )
        exp_row = await cur.fetchone()

    rev = int(doc_row["revenue"]) if doc_row else 0
    cogs = int(doc_row["cogs"]) if doc_row else 0
    expenses = int(exp_row["expenses"]) if exp_row else 0
    gross = rev - cogs
    margin_bps = (gross * 10_000) // rev if rev > 0 else 0
    return PnlReport(
        revenue_minor=MinorMoney(rev),
        cogs_minor=MinorMoney(cogs),
        gross_profit_minor=MinorMoney(gross),
        expenses_minor=MinorMoney(expenses),
        net_profit_minor=MinorMoney(gross - expenses),
        gross_margin_bps=margin_bps,
    )
