"""Finance service: payments, counterparty settlements, Cashflow (DDS), and P&L."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from psycopg.rows import dict_row
from sqlalchemy.dialects import postgresql

from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.errors import ClosedPeriodError
from bormosklad.core.money import MinorMoney
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7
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
from bormosklad.modules.finance.tables import (
    counterparty_balances_table,
    finance_ledger_table,
    payment_articles_table,
)

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


async def list_payments(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    limit: int = 100,
    offset: int = 0,
) -> list[PaymentRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.select(finance_ledger_table)
            .where(
                finance_ledger_table.c.tenant_id == tenant_id,
                finance_ledger_table.c.is_active.is_(True),
            )
            .order_by(finance_ledger_table.c.moment.desc(), finance_ledger_table.c.id.desc())
            .limit(limit)
            .offset(offset)
        )
        rows = await fetch_all_sa(conn, stmt)
        return [PaymentRead.model_validate(r) for r in rows]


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
                include_in_mp_pnl=payload.include_in_mp_pnl,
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
    effective_moment = payload.moment or now

    async with tenant_tx(pool, tenant_id) as conn:
        cp_cur = await conn.execute(
            "SELECT closed_periods FROM tenants WHERE id = %s",
            (tenant_id,),
        )
        cp_row = await cp_cur.fetchone()
        if cp_row is not None and cp_row[0]:
            periods: dict[str, str] = cp_row[0]
            candidates = [
                datetime.fromisoformat(periods[k]).astimezone(UTC)
                for k in (payload.doc_type, "*")
                if periods.get(k)
            ]
            if candidates and effective_moment.astimezone(UTC) <= max(candidates):
                raise ClosedPeriodError(
                    f"Payment {payload.doc_type} at {effective_moment.isoformat()} "
                    f"is in closed period"
                )
        values_dict = {
            "id": uuid7(),
            "tenant_id": tenant_id,
            "doc_type": payload.doc_type,
            "doc_number": payload.doc_number,
            "moment": payload.moment or now,
            "applicable": payload.applicable,
            "organization_id": payload.organization_id,
            "counterparty_id": payload.counterparty_id,
            "contract_id": payload.contract_id,
            "article_id": payload.article_id,
            "linked_doc_id": payload.linked_doc_id,
            "amount_minor": payload.amount_minor,
            "direction": direction,
            "purpose": payload.purpose,
            "sync_id": payload.sync_id,
            "is_active": True,
            "created_at": now,
        }
        if payload.sync_id is not None:
            stmt = (
                postgresql.insert(finance_ledger_table)
                .values(**values_dict)
                .on_conflict_do_nothing(index_elements=["tenant_id", "doc_type", "sync_id"])
                .returning(*finance_ledger_table.c)
            )
            row = await fetch_one_sa(conn, stmt)
            if row is None:
                existing_stmt = sa.select(finance_ledger_table).where(
                    finance_ledger_table.c.tenant_id == tenant_id,
                    finance_ledger_table.c.doc_type == payload.doc_type,
                    finance_ledger_table.c.sync_id == payload.sync_id,
                )
                existing = await fetch_one_sa(conn, existing_stmt)
                assert existing is not None
                return PaymentRead.model_validate(existing)
        else:
            stmt = (
                sa.insert(finance_ledger_table)
                .values(**values_dict)
                .returning(*finance_ledger_table.c)
            )
            row = await fetch_one_sa(conn, stmt)
            assert row is not None

        if payload.applicable and payload.counterparty_id is not None:
            # Unified sign convention ('counterparty debt to us'):
            # paymentin/cashin (direction=+1) REDUCE debt (-amount),
            # paymentout/cashout (direction=-1) INCREASE balance (+amount).
            delta = -payload.amount_minor * direction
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

        if payload.applicable and payload.doc_type in ("paymentout", "cashout"):
            cur_bridge = await conn.execute(
                """
                SELECT 1
                FROM bridge_connections AS bc
                LEFT JOIN payment_articles AS pa
                  ON pa.tenant_id = bc.tenant_id AND pa.id = %s
                WHERE bc.tenant_id = %s
                  AND bc.peer_product = 'bormostats'
                  AND bc.status = 'ACTIVE'
                  AND COALESCE((bc.sync_options_json->>'sync_opex_expenses')::boolean, TRUE) IS TRUE
                  AND COALESCE(pa.include_in_mp_pnl, TRUE) IS TRUE
                LIMIT 1
                """,
                (payload.article_id, tenant_id),
            )
            if await cur_bridge.fetchone() is not None:
                pid_str = str(row["id"])
                await enqueue_task(
                    conn,
                    queue_name="integrations",
                    task_name="integrations.bridge_push_opex",
                    args={"tenant_id": str(tenant_id), "payment_ids": [pid_str]},
                    lock=f"bridge_opex:{tenant_id}",
                    queueing_lock=f"bridge_opex:{tenant_id}:{pid_str}",
                )

        return PaymentRead.model_validate(row)


async def _enqueue_bridge_opex_if_active(
    conn: AsyncConnection,
    tenant_id: UUID,
    payment_id: UUID,
    article_id: UUID | None,
) -> bool:
    cur_bridge = await conn.execute(
        """
        SELECT 1
        FROM bridge_connections AS bc
        LEFT JOIN payment_articles AS pa
          ON pa.tenant_id = bc.tenant_id AND pa.id = %s
        WHERE bc.tenant_id = %s
          AND bc.peer_product = 'bormostats'
          AND bc.status = 'ACTIVE'
          AND COALESCE((bc.sync_options_json->>'sync_opex_expenses')::boolean, TRUE) IS TRUE
          AND COALESCE(pa.include_in_mp_pnl, TRUE) IS TRUE
        LIMIT 1
        """,
        (article_id, tenant_id),
    )
    if await cur_bridge.fetchone() is not None:
        pid_str = str(payment_id)
        await enqueue_task(
            conn,
            queue_name="integrations",
            task_name="integrations.bridge_push_opex",
            args={"tenant_id": str(tenant_id), "payment_ids": [pid_str]},
            lock=f"bridge_opex:{tenant_id}",
            queueing_lock=f"bridge_opex:{tenant_id}:{pid_str}",
        )
        return True
    return False


async def _check_finance_closed_period(
    conn: AsyncConnection, tenant_id: UUID, doc_type: str, moment: datetime
) -> None:
    from bormosklad.core.errors import ClosedPeriodError

    cur = await conn.execute(
        "SELECT closed_periods FROM tenants WHERE id = %s",
        (tenant_id,),
    )
    t_row = await cur.fetchone()
    if t_row is None or not t_row[0]:
        return
    closed_map = dict(t_row[0])
    candidates: list[datetime] = []
    for key in (doc_type, "*"):
        raw = closed_map.get(key)
        if raw:
            candidates.append(datetime.fromisoformat(str(raw)))
    if candidates:
        cutoff_dt = max(candidates)
        if moment <= cutoff_dt:
            raise ClosedPeriodError(
                f"Cannot mutate {doc_type} in closed period (<= {cutoff_dt.isoformat()})"
            )


async def update_payment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payment_id: UUID,
    payload: PaymentUpdate,
) -> PaymentRead | None:
    """Update a payment, reversing old counterparty_balances delta and applying new delta."""
    async with tenant_tx(pool, tenant_id) as conn:
        existing_row = await fetch_one_sa(
            conn,
            sa.select(finance_ledger_table)
            .where(
                finance_ledger_table.c.tenant_id == tenant_id,
                finance_ledger_table.c.id == payment_id,
                finance_ledger_table.c.is_active.is_(True),
            )
            .with_for_update(),
        )
        if existing_row is None:
            return None
        old_doc_type = str(existing_row["doc_type"])
        old_moment: datetime = existing_row["moment"]
        old_applicable = bool(existing_row["applicable"])
        old_cp_id: UUID | None = existing_row["counterparty_id"]
        old_amount = int(existing_row["amount_minor"])
        old_direction = int(existing_row["direction"])
        old_article_id: UUID | None = existing_row["article_id"]
        await _check_finance_closed_period(conn, tenant_id, old_doc_type, old_moment)

        fields_set = payload.model_fields_set
        new_moment = (
            payload.moment
            if ("moment" in fields_set and payload.moment is not None)
            else old_moment
        )
        await _check_finance_closed_period(conn, tenant_id, old_doc_type, new_moment)
        new_applicable = (
            payload.applicable
            if ("applicable" in fields_set and payload.applicable is not None)
            else old_applicable
        )
        new_cp_id = payload.counterparty_id if "counterparty_id" in fields_set else old_cp_id
        new_amount = (
            int(payload.amount_minor)
            if ("amount_minor" in fields_set and payload.amount_minor is not None)
            else old_amount
        )
        new_article_id = (
            payload.article_id if "article_id" in fields_set else existing_row["article_id"]
        )
        updates: dict[str, Any] = {
            "moment": new_moment,
            "applicable": new_applicable,
            "counterparty_id": new_cp_id,
            "amount_minor": new_amount,
            "article_id": new_article_id,
        }
        for col in ("doc_number", "contract_id", "linked_doc_id", "purpose"):
            if col in fields_set:
                updates[col] = getattr(payload, col)

        if old_applicable and old_cp_id is not None and old_amount != 0:
            old_delta = -old_amount * old_direction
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
                (tenant_id, old_cp_id, -old_delta),
            )

        updated = await fetch_one_sa(
            conn,
            sa.update(finance_ledger_table)
            .where(
                finance_ledger_table.c.tenant_id == tenant_id,
                finance_ledger_table.c.id == payment_id,
            )
            .values(**updates)
            .returning(*finance_ledger_table.c),
        )
        assert updated is not None

        if new_applicable and new_cp_id is not None and new_amount != 0:
            new_delta = -new_amount * old_direction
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
                (tenant_id, new_cp_id, new_delta),
            )

        if old_doc_type in ("paymentout", "cashout"):
            enqueued = await _enqueue_bridge_opex_if_active(
                conn, tenant_id, payment_id, new_article_id
            )
            if not enqueued and (
                old_article_id != new_article_id or old_applicable != new_applicable
            ):
                await _enqueue_bridge_opex_if_active(conn, tenant_id, payment_id, old_article_id)

        return PaymentRead.model_validate(updated)


async def delete_payment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payment_id: UUID,
) -> bool:
    """Soft-delete (unpost) a payment, reverting counterparty_balances & syncing OPEX tombstone."""
    async with tenant_tx(pool, tenant_id) as conn:
        existing_row = await fetch_one_sa(
            conn,
            sa.select(finance_ledger_table)
            .where(
                finance_ledger_table.c.tenant_id == tenant_id,
                finance_ledger_table.c.id == payment_id,
                finance_ledger_table.c.is_active.is_(True),
            )
            .with_for_update(),
        )
        if existing_row is None:
            return False
        old_doc_type = str(existing_row["doc_type"])
        old_moment: datetime = existing_row["moment"]
        await _check_finance_closed_period(conn, tenant_id, old_doc_type, old_moment)

        if bool(existing_row["applicable"]) and existing_row["counterparty_id"] is not None:
            old_delta = -int(existing_row["amount_minor"]) * int(existing_row["direction"])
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
                (tenant_id, existing_row["counterparty_id"], -old_delta),
            )

        await conn.execute(
            """
            UPDATE finance_ledger
            SET is_active = FALSE, applicable = FALSE
            WHERE tenant_id = %s AND id = %s
            """,
            (tenant_id, payment_id),
        )
        if old_doc_type in ("paymentout", "cashout"):
            await _enqueue_bridge_opex_if_active(
                conn, tenant_id, payment_id, existing_row["article_id"]
            )
        return True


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
                    CASE WHEN d.doc_type IN ('demand', 'retaildemand')
                         THEN ROUND(d.sum_minor * (
                             CASE
                                 WHEN cur.id IS NOT NULL AND cur.multiplicity > 0 THEN
                                     CASE WHEN cur.is_indirect AND d.currency_rate > 0
                                          THEN (1.0 / d.currency_rate) * cur.multiplicity
                                          ELSE d.currency_rate / cur.multiplicity
                                     END
                                 ELSE d.currency_rate
                             END
                         ))::bigint
                         WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn')
                         THEN -ROUND(d.sum_minor * (
                             CASE
                                 WHEN cur.id IS NOT NULL AND cur.multiplicity > 0 THEN
                                     CASE WHEN cur.is_indirect AND d.currency_rate > 0
                                          THEN (1.0 / d.currency_rate) * cur.multiplicity
                                          ELSE d.currency_rate / cur.multiplicity
                                     END
                                 ELSE d.currency_rate
                             END
                         ))::bigint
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
            LEFT JOIN currencies AS cur
              ON cur.tenant_id = d.tenant_id AND cur.code = d.currency_code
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
            SELECT COALESCE(SUM(fl.amount_minor), 0) AS expenses
            FROM finance_ledger AS fl
            LEFT JOIN payment_articles AS pa
              ON pa.tenant_id = fl.tenant_id AND pa.id = fl.article_id
            LEFT JOIN documents AS ld
              ON ld.tenant_id = fl.tenant_id AND ld.id = fl.linked_doc_id
            WHERE fl.tenant_id = %s
              AND fl.is_active = TRUE
              AND fl.applicable = TRUE
              AND fl.direction = -1
              AND (pa.id IS NULL OR pa.kind IN ('EXPENSE', 'BOTH'))
              AND (ld.id IS NULL OR ld.doc_type NOT IN ('supply', 'enter', 'purchaseorder'))
              AND fl.moment >= %s
              AND fl.moment <= %s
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
