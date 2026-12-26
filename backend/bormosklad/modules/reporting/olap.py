"""OLAP analytical marts (DuckDB/Polars-compatible + optional ClickHouse Tier 3 exporter)."""

from __future__ import annotations

import re
from datetime import datetime  # noqa: TC003
from typing import TYPE_CHECKING, Any, Self
from uuid import UUID  # noqa: TC003

import httpx
import orjson
from psycopg.rows import dict_row

from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney

_CLICKHOUSE_TABLE_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


async def build_olap_profit_mart(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    from_dt: datetime,
    to_dt: datetime,
    *,
    allowed_warehouse_ids: Sequence[UUID] | None = None,
) -> list[dict[str, Any]]:
    """Aggregate monthly/SKU profitability mart (compatible with pg_duckdb / Polars)."""
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT
                date_trunc('month', d.moment) AS month_bucket,
                dl.assortment_id,
                SUM(
                    CASE WHEN d.doc_type IN ('demand', 'retaildemand') THEN dl.quantity
                         ELSE -dl.quantity END
                ) AS total_qty,
                COALESCE(SUM(
                    CASE WHEN d.doc_type IN ('demand', 'retaildemand') THEN
                        ROUND(
                            (dl.quantity * dl.price_minor * (10000 - dl.discount_bps)) / 10000.0
                            * CASE
                                WHEN d.vat_enabled AND NOT d.vat_included AND dl.vat_rate > 0
                                THEN (100 + dl.vat_rate) / 100.0
                                ELSE 1.0
                              END
                            * (CASE
                                WHEN cur.id IS NOT NULL AND cur.multiplicity > 0 THEN
                                    CASE WHEN cur.is_indirect AND d.currency_rate > 0
                                         THEN (1.0 / d.currency_rate) * cur.multiplicity
                                         ELSE d.currency_rate / cur.multiplicity
                                    END
                                ELSE d.currency_rate
                              END)
                        )::bigint
                    ELSE
                        -ROUND(
                            (dl.quantity * dl.price_minor * (10000 - dl.discount_bps)) / 10000.0
                            * CASE
                                WHEN d.vat_enabled AND NOT d.vat_included AND dl.vat_rate > 0
                                THEN (100 + dl.vat_rate) / 100.0
                                ELSE 1.0
                              END
                            * (CASE
                                WHEN cur.id IS NOT NULL AND cur.multiplicity > 0 THEN
                                    CASE WHEN cur.is_indirect AND d.currency_rate > 0
                                         THEN (1.0 / d.currency_rate) * cur.multiplicity
                                         ELSE d.currency_rate / cur.multiplicity
                                    END
                                ELSE d.currency_rate
                              END)
                        )::bigint
                    END
                ), 0) AS revenue_minor,
                COALESCE(SUM(
                    CASE WHEN d.doc_type IN ('demand', 'retaildemand') THEN dl.computed_cost_minor
                         ELSE -dl.computed_cost_minor END
                ), 0) AS cogs_minor
            FROM documents AS d
            JOIN document_lines AS dl ON dl.tenant_id = d.tenant_id AND dl.document_id = d.id
            LEFT JOIN currencies AS cur
              ON cur.tenant_id = d.tenant_id AND cur.code = d.currency_code
            WHERE d.tenant_id = %s
              AND d.applicable = TRUE
              AND d.deleted_at IS NULL
              AND d.doc_type IN ('demand', 'retaildemand', 'salesreturn', 'retailsalesreturn')
              AND d.moment >= %s
              AND d.moment <= %s
              AND (%s::uuid[] IS NULL OR d.warehouse_id = ANY(%s))
            GROUP BY date_trunc('month', d.moment), dl.assortment_id
            ORDER BY month_bucket ASC
            """,
            (
                tenant_id,
                from_dt,
                to_dt,
                list(allowed_warehouse_ids) if allowed_warehouse_ids is not None else None,
                list(allowed_warehouse_ids) if allowed_warehouse_ids is not None else [],
            ),
        )
        rows = await cur.fetchall()
    return [
        {
            "month": r["month_bucket"].isoformat(),
            "assortment_id": str(r["assortment_id"]),
            "total_qty": str(r["total_qty"]),
            "revenue_minor": MinorMoney(int(r["revenue_minor"])),
            "cogs_minor": MinorMoney(int(r["cogs_minor"])),
            "profit_minor": MinorMoney(int(r["revenue_minor"]) - int(r["cogs_minor"])),
        }
        for r in rows
    ]


class ClickHouseTier3Exporter:
    """Optional Tier 3 ClickHouse HTTP JSONEachRow exporter."""

    def __init__(
        self,
        endpoint_url: str = "http://clickhouse:8123",
        *,
        user: str = "",
        password: str = "",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.endpoint_url = endpoint_url.rstrip("/")
        self.user = user
        self.password = password
        self._client = client
        self._owns_client = client is None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=10.0)
            self._owns_client = True
        return self._client

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        await self.aclose()

    async def export_rows(self, table: str, rows: list[dict[str, Any]]) -> int:
        if not _CLICKHOUSE_TABLE_RE.match(table):
            raise BormoSkladError(f"Invalid ClickHouse table name: {table!r}", code=4020)
        if not rows:
            return 0
        body = b"\n".join(orjson.dumps(r) for r in rows)
        headers: dict[str, str] = {}
        if self.user:
            headers["X-ClickHouse-User"] = self.user
        if self.password:
            headers["X-ClickHouse-Key"] = self.password
        client = self._get_client()
        resp = await client.post(
            f"{self.endpoint_url}/?query=INSERT+INTO+{table}+FORMAT+JSONEachRow",
            content=body,
            headers=headers,
        )
        resp.raise_for_status()
        return len(rows)
