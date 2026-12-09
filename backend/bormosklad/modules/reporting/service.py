"""Management reporting service: Stock (with aging), Turnover, Profitability."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from psycopg.rows import dict_row

from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney
from bormosklad.modules.reporting.schemas import (
    CounterpartySettlementRow,
    ProfitReportRow,
    StockReportRow,
    TurnoverReportRow,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


async def get_stock_report(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    warehouse_id: UUID | None = None,
    can_view_cost: bool = True,
    as_of: datetime | None = None,
) -> list[StockReportRow]:
    now = as_of or datetime.now(UTC)
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT
                sb.warehouse_id,
                sb.assortment_id,
                a.name AS assortment_name,
                sb.stock_qty,
                sb.reserve_qty,
                sb.intransit_qty,
                sb.available_qty,
                sb.total_cost_minor,
                COALESCE((
                    SELECT (
                        SUM(
                            f.remaining_qty * GREATEST(
                                0, EXTRACT(EPOCH FROM (%s - f.receipt_moment)) / 86400
                            )
                        ) / NULLIF(SUM(f.remaining_qty), 0)
                    )::int
                    FROM fifo_cost_layers AS f
                    WHERE f.tenant_id = sb.tenant_id
                      AND f.warehouse_id = sb.warehouse_id
                      AND f.assortment_id = sb.assortment_id
                      AND f.remaining_qty > 0
                ), 0) AS avg_age_days
            FROM stock_balances AS sb
            JOIN assortment AS a
              ON a.tenant_id = sb.tenant_id AND a.id = sb.assortment_id
            WHERE sb.tenant_id = %s
              AND (%s::uuid IS NULL OR sb.warehouse_id = %s::uuid)
            ORDER BY a.name ASC, sb.warehouse_id ASC
            """,
            (now, tenant_id, warehouse_id, warehouse_id),
        )
        rows = await cur.fetchall()

    return [
        StockReportRow(
            warehouse_id=r["warehouse_id"],
            assortment_id=r["assortment_id"],
            assortment_name=r["assortment_name"],
            stock_qty=Decimal(r["stock_qty"]),
            reserve_qty=Decimal(r["reserve_qty"]),
            intransit_qty=Decimal(r["intransit_qty"]),
            available_qty=Decimal(r["available_qty"]),
            total_cost_minor=MinorMoney(int(r["total_cost_minor"])) if can_view_cost else None,
            avg_age_days=int(r["avg_age_days"] or 0),
        )
        for r in rows
    ]


async def get_turnover_report(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    from_dt: datetime,
    to_dt: datetime,
    *,
    warehouse_id: UUID | None = None,
    allowed_warehouse_ids: Sequence[UUID] | None = None,
    can_view_cost: bool = True,
) -> list[TurnoverReportRow]:
    allowed_arr = list(allowed_warehouse_ids) if allowed_warehouse_ids else None
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT
                sl.assortment_id,
                a.name AS assortment_name,
                COALESCE(
                    SUM(CASE WHEN sl.direction = 1 THEN sl.qty_delta ELSE 0 END), 0
                ) AS inward_qty,
                COALESCE(
                    SUM(CASE WHEN sl.direction = 1 THEN sl.computed_cost_minor ELSE 0 END), 0
                ) AS inward_cost,
                COALESCE(
                    SUM(CASE WHEN sl.direction = -1 THEN sl.qty_delta ELSE 0 END), 0
                ) AS outward_qty,
                COALESCE(
                    SUM(CASE WHEN sl.direction = -1 THEN sl.computed_cost_minor ELSE 0 END), 0
                ) AS outward_cost
            FROM stock_ledger AS sl
            JOIN assortment AS a
              ON a.tenant_id = sl.tenant_id AND a.id = sl.assortment_id
            WHERE sl.tenant_id = %s
              AND sl.is_active = TRUE
              AND sl.moment >= %s
              AND sl.moment <= %s
              AND (%s::uuid IS NULL OR sl.warehouse_id = %s::uuid)
              AND (%s::uuid[] IS NULL OR sl.warehouse_id = ANY(%s::uuid[]))
            GROUP BY sl.assortment_id, a.name
            ORDER BY a.name ASC
            """,
            (tenant_id, from_dt, to_dt, warehouse_id, warehouse_id, allowed_arr, allowed_arr),
        )
        rows = await cur.fetchall()

    return [
        TurnoverReportRow(
            assortment_id=r["assortment_id"],
            assortment_name=r["assortment_name"],
            inward_qty=Decimal(r["inward_qty"]),
            inward_cost_minor=MinorMoney(int(r["inward_cost"])) if can_view_cost else None,
            outward_qty=Decimal(r["outward_qty"]),
            outward_cost_minor=MinorMoney(int(r["outward_cost"])) if can_view_cost else None,
        )
        for r in rows
    ]


_LINE_NET_REV_SQL = """
    ROUND(
        (dl.quantity * dl.price_minor * (10000 - dl.discount_bps)) / 10000.0
        * CASE
            WHEN d.vat_enabled AND NOT d.vat_included AND dl.vat_rate > 0
            THEN (100 + dl.vat_rate) / 100.0
            ELSE 1.0
          END
        * d.currency_rate
    )::bigint
"""


_COMMISSION_SQL = """
CASE WHEN ct.contract_type = 'Commission'
      AND dl.line_no = (
          SELECT MIN(dl2.line_no)
          FROM document_lines AS dl2
          WHERE dl2.tenant_id = d.tenant_id AND dl2.document_id = d.id
      )
     THEN CASE WHEN d.doc_type IN ('demand', 'retaildemand')
               THEN COALESCE(
                   NULLIF(d.attributes_json->>'commission_minor', '')::bigint,
                   d.overhead_minor,
                   0
               )
               WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn')
               THEN -COALESCE(
                   NULLIF(d.attributes_json->>'commission_minor', '')::bigint,
                   d.overhead_minor,
                   0
               )
               ELSE 0 END
     ELSE 0 END
"""


async def get_profitability_report(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    from_dt: datetime,
    to_dt: datetime,
    *,
    group_by: str = "product",
    can_view_cost: bool = True,
) -> list[ProfitReportRow]:
    """Profitability by product/counterparty/employee (returns -> original sale owner)."""
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        if group_by == "employee":
            await cur.execute(
                f"""
                SELECT
                    COALESCE(orig.owner_id, d.owner_id) AS group_id,
                    COALESCE(e.name, 'Unassigned') AS group_name,
                    COALESCE(SUM(
                        CASE WHEN d.doc_type IN ('demand', 'retaildemand')
                             THEN ({_LINE_NET_REV_SQL})
                             WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn')
                             THEN -({_LINE_NET_REV_SQL})
                             ELSE 0 END
                    ), 0) AS revenue,
                    COALESCE(SUM(
                        CASE WHEN d.doc_type IN ('demand', 'retaildemand')
                             THEN dl.computed_cost_minor
                             WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn')
                             THEN -dl.computed_cost_minor
                             ELSE 0 END
                    ), 0) AS cogs,
                    COALESCE(SUM({_COMMISSION_SQL}), 0) AS commission
                FROM documents AS d
                JOIN document_lines AS dl ON dl.tenant_id = d.tenant_id AND dl.document_id = d.id
                LEFT JOIN contracts AS ct ON ct.tenant_id = d.tenant_id AND ct.id = d.contract_id
                LEFT JOIN LATERAL (
                    SELECT lnk.parent_doc_id
                    FROM document_links AS lnk
                    JOIN documents AS p
                      ON p.tenant_id = lnk.tenant_id AND p.id = lnk.parent_doc_id
                    WHERE lnk.tenant_id = d.tenant_id
                      AND lnk.child_doc_id = d.id
                      AND d.doc_type IN ('salesreturn', 'retailsalesreturn')
                      AND p.doc_type IN ('demand', 'retaildemand')
                    ORDER BY lnk.parent_doc_id
                    LIMIT 1
                ) AS lnk ON TRUE
                LEFT JOIN documents AS orig
                  ON orig.tenant_id = d.tenant_id
                 AND orig.id = lnk.parent_doc_id
                 AND orig.doc_type IN ('demand', 'retaildemand')
                LEFT JOIN employees AS e
                  ON e.tenant_id = d.tenant_id AND e.id = COALESCE(orig.owner_id, d.owner_id)
                WHERE d.tenant_id = %s
                  AND d.applicable = TRUE
                  AND d.deleted_at IS NULL
                  AND d.doc_type IN ('demand', 'retaildemand', 'salesreturn', 'retailsalesreturn')
                  AND d.moment >= %s
                  AND d.moment <= %s
                GROUP BY COALESCE(orig.owner_id, d.owner_id), COALESCE(e.name, 'Unassigned')
                """,  # noqa: S608
                (tenant_id, from_dt, to_dt),
            )
        elif group_by == "counterparty":
            await cur.execute(
                f"""
                SELECT
                    d.counterparty_id AS group_id,
                    COALESCE(c.name, 'Retail / Anonymous') AS group_name,
                    COALESCE(SUM(
                        CASE WHEN d.doc_type IN ('demand', 'retaildemand')
                             THEN ({_LINE_NET_REV_SQL})
                             WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn')
                             THEN -({_LINE_NET_REV_SQL})
                             ELSE 0 END
                    ), 0) AS revenue,
                    COALESCE(SUM(
                        CASE WHEN d.doc_type IN ('demand', 'retaildemand')
                             THEN dl.computed_cost_minor
                             WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn')
                             THEN -dl.computed_cost_minor
                             ELSE 0 END
                    ), 0) AS cogs,
                    COALESCE(SUM({_COMMISSION_SQL}), 0) AS commission
                FROM documents AS d
                JOIN document_lines AS dl ON dl.tenant_id = d.tenant_id AND dl.document_id = d.id
                LEFT JOIN contracts AS ct ON ct.tenant_id = d.tenant_id AND ct.id = d.contract_id
                LEFT JOIN counterparties AS c
                  ON c.tenant_id = d.tenant_id AND c.id = d.counterparty_id
                WHERE d.tenant_id = %s
                  AND d.applicable = TRUE
                  AND d.deleted_at IS NULL
                  AND d.doc_type IN ('demand', 'retaildemand', 'salesreturn', 'retailsalesreturn')
                  AND d.moment >= %s
                  AND d.moment <= %s
                GROUP BY d.counterparty_id, COALESCE(c.name, 'Retail / Anonymous')
                """,  # noqa: S608
                (tenant_id, from_dt, to_dt),
            )
        else:
            await cur.execute(
                f"""
                SELECT
                    dl.assortment_id AS group_id,
                    a.name AS group_name,
                    COALESCE(SUM(
                        CASE WHEN d.doc_type IN ('demand', 'retaildemand')
                             THEN ({_LINE_NET_REV_SQL})
                             WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn')
                             THEN -({_LINE_NET_REV_SQL})
                             ELSE 0 END
                    ), 0) AS revenue,
                    COALESCE(SUM(
                        CASE WHEN d.doc_type IN ('demand', 'retaildemand')
                             THEN dl.computed_cost_minor
                             WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn')
                             THEN -dl.computed_cost_minor
                             ELSE 0 END
                    ), 0) AS cogs,
                    COALESCE(SUM({_COMMISSION_SQL}), 0) AS commission
                FROM documents AS d
                JOIN document_lines AS dl ON dl.tenant_id = d.tenant_id AND dl.document_id = d.id
                LEFT JOIN contracts AS ct ON ct.tenant_id = d.tenant_id AND ct.id = d.contract_id
                JOIN assortment AS a ON a.tenant_id = d.tenant_id AND a.id = dl.assortment_id
                WHERE d.tenant_id = %s
                  AND d.applicable = TRUE
                  AND d.deleted_at IS NULL
                  AND d.doc_type IN ('demand', 'retaildemand', 'salesreturn', 'retailsalesreturn')
                  AND d.moment >= %s
                  AND d.moment <= %s
                GROUP BY dl.assortment_id, a.name
                """,  # noqa: S608
                (tenant_id, from_dt, to_dt),
            )
        rows = await cur.fetchall()

    out: list[ProfitReportRow] = []
    for r in rows:
        rev = int(r["revenue"])
        cogs = int(r["cogs"])
        commission = int(r["commission"])
        profit = rev - cogs - commission
        margin_bps = (profit * 10_000) // rev if rev > 0 else 0
        out.append(
            ProfitReportRow(
                group_id=r["group_id"],
                group_name=str(r["group_name"]),
                revenue_minor=MinorMoney(rev),
                cogs_minor=MinorMoney(cogs) if can_view_cost else None,
                profit_minor=MinorMoney(profit) if can_view_cost else None,
                margin_bps=margin_bps if can_view_cost else None,
            )
        )
    return out


async def get_counterparty_settlements_report(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> list[CounterpartySettlementRow]:
    """Full mutual settlements report (demands, supplies, returns, and payments)."""
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            WITH doc_agg AS (
                SELECT
                    d.counterparty_id,
                    COALESCE(SUM(CASE
                        WHEN d.doc_type IN ('demand', 'retaildemand')
                            THEN ROUND(d.sum_minor * d.currency_rate)::bigint
                        WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn')
                            THEN -ROUND(d.sum_minor * d.currency_rate)::bigint
                        ELSE 0 END), 0) AS demands_minor,
                    COALESCE(SUM(CASE
                        WHEN d.doc_type = 'supply'
                            THEN ROUND(d.sum_minor * d.currency_rate)::bigint
                        WHEN d.doc_type = 'purchasereturn'
                            THEN -ROUND(d.sum_minor * d.currency_rate)::bigint
                        ELSE 0 END), 0) AS supplies_minor
                FROM documents AS d
                WHERE d.tenant_id = %s
                  AND d.applicable = TRUE
                  AND d.deleted_at IS NULL
                  AND d.counterparty_id IS NOT NULL
                GROUP BY d.counterparty_id
            ),
            pay_agg AS (
                SELECT
                    fl.counterparty_id,
                    COALESCE(SUM(CASE
                        WHEN fl.direction = 1 THEN fl.amount_minor ELSE 0 END), 0
                    ) AS payments_in_minor,
                    COALESCE(SUM(CASE
                        WHEN fl.direction = -1 THEN fl.amount_minor ELSE 0 END), 0
                    ) AS payments_out_minor
                FROM finance_ledger AS fl
                WHERE fl.tenant_id = %s
                  AND fl.is_active = TRUE
                  AND fl.applicable = TRUE
                  AND fl.counterparty_id IS NOT NULL
                GROUP BY fl.counterparty_id
            )
            SELECT
                c.id AS counterparty_id,
                c.name AS counterparty_name,
                COALESCE(da.demands_minor, 0) AS demands_minor,
                COALESCE(da.supplies_minor, 0) AS supplies_minor,
                COALESCE(pa.payments_in_minor, 0) AS payments_in_minor,
                COALESCE(pa.payments_out_minor, 0) AS payments_out_minor
            FROM counterparties AS c
            LEFT JOIN doc_agg AS da ON da.counterparty_id = c.id
            LEFT JOIN pay_agg AS pa ON pa.counterparty_id = c.id
            WHERE c.tenant_id = %s
              AND (
                COALESCE(da.demands_minor, 0) != 0
                OR COALESCE(da.supplies_minor, 0) != 0
                OR COALESCE(pa.payments_in_minor, 0) != 0
                OR COALESCE(pa.payments_out_minor, 0) != 0
              )
            ORDER BY c.name ASC
            """,
            (tenant_id, tenant_id, tenant_id),
        )
        rows = await cur.fetchall()

    out: list[CounterpartySettlementRow] = []
    for r in rows:
        dem = int(r["demands_minor"])
        sup = int(r["supplies_minor"])
        pin = int(r["payments_in_minor"])
        pout = int(r["payments_out_minor"])
        bal = dem - sup - pin + pout
        out.append(
            CounterpartySettlementRow(
                counterparty_id=r["counterparty_id"],
                counterparty_name=str(r["counterparty_name"]),
                demands_minor=MinorMoney(dem),
                supplies_minor=MinorMoney(sup),
                payments_in_minor=MinorMoney(pin),
                payments_out_minor=MinorMoney(pout),
                balance_minor=MinorMoney(bal),
            )
        )
    return out
