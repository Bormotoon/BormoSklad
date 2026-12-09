"""Built-in MCP server (read-only default, draft-only writes, strict can_view_cost)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from psycopg.rows import dict_row
from pydantic import TypeAdapter

from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney, minor_to_decimal

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

_DOC_TYPE_ADAPTER: TypeAdapter[
    Literal[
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
    ]
] = TypeAdapter(
    Literal[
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
    ]
)

MCP_PROTOCOL_VERSION = "2026-07-28"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_stock_balances",
        "description": "Read-only current stock balances (masks cost when can_view_cost=False).",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {"warehouse_id": {"type": "string"}},
        },
    },
    {
        "name": "get_profitability_summary",
        "description": "Read-only profitability summary (respects can_view_cost).",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {"days": {"type": "integer", "default": 30}},
        },
    },
    {
        "name": "list_orders",
        "description": "Read-only list of customerorder / purchaseorder documents.",
        "annotations": {"readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {"doc_type": {"type": "string", "default": "customerorder"}},
        },
    },
    {
        "name": "create_draft_document",
        "description": "Create an unposted draft document (applicable=False).",
        "annotations": {"readOnlyHint": False},
        "inputSchema": {
            "type": "object",
            "required": ["doc_type", "doc_number", "organization_id"],
            "properties": {
                "doc_type": {"type": "string"},
                "doc_number": {"type": "string"},
                "organization_id": {"type": "string"},
            },
        },
    },
]


async def execute_mcp_tool(
    pool: AsyncConnectionPool[AsyncConnection],
    *,
    tenant_id: UUID,
    actor_id: UUID | None,
    can_view_cost: bool,
    tool_name: str,
    arguments: dict[str, Any],
    allowed_warehouse_ids: list[UUID] | None = None,
    emp_department_id: UUID | None = None,
) -> dict[str, Any]:
    """Execute an MCP tool inside `tenant_tx` enforcing `can_view_cost`, ABAC, and audit logging."""
    if tool_name == "get_stock_balances":
        wh_id = UUID(str(arguments["warehouse_id"])) if arguments.get("warehouse_id") else None
        if wh_id is not None and allowed_warehouse_ids and wh_id not in allowed_warehouse_ids:
            raise BormoSkladError("Access denied to warehouse", code=4033)
        async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT sb.warehouse_id, sb.assortment_id, a.name,
                       sb.stock_qty, sb.reserve_qty, sb.available_qty, sb.total_cost_minor
                FROM stock_balances AS sb
                JOIN assortment AS a ON a.tenant_id = sb.tenant_id AND a.id = sb.assortment_id
                WHERE sb.tenant_id = %s
                  AND (%s::uuid IS NULL OR sb.warehouse_id = %s::uuid)
                  AND (%s::uuid[] IS NULL OR sb.warehouse_id = ANY(%s::uuid[]))
                ORDER BY a.name
                LIMIT 100
                """,
                (tenant_id, wh_id, wh_id, allowed_warehouse_ids, allowed_warehouse_ids),
            )
            rows = await cur.fetchall()
        return {
            "items": [
                {
                    "warehouse_id": str(r["warehouse_id"]),
                    "assortment_id": str(r["assortment_id"]),
                    "name": r["name"],
                    "stock_qty": str(r["stock_qty"]),
                    "reserve_qty": str(r["reserve_qty"]),
                    "available_qty": str(r["available_qty"]),
                    "total_cost": (
                        str(minor_to_decimal(MinorMoney(int(r["total_cost_minor"]))))
                        if can_view_cost
                        else "RESTRICTED: insufficient permissions (can_view_cost=False)"
                    ),
                }
                for r in rows
            ]
        }

    if tool_name == "get_profitability_summary":
        if not can_view_cost:
            return {
                "error": "RESTRICTED: insufficient permissions (can_view_cost=False)",
                "revenue": "RESTRICTED",
                "cogs": "RESTRICTED",
                "profit": "RESTRICTED",
            }
        days = int(arguments.get("days", 30))
        if not 1 <= days <= 3650:
            raise ValueError("days must be between 1 and 3650")
        since = datetime.now(UTC) - timedelta(days=days)
        async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT
                    COALESCE(SUM(
                        CASE WHEN d.doc_type IN ('demand', 'retaildemand') THEN
                            ROUND(
                                (dl.quantity * dl.price_minor * (10000 - dl.discount_bps)) / 10000.0
                                * CASE
                                    WHEN d.vat_enabled AND NOT d.vat_included AND dl.vat_rate > 0
                                    THEN (100 + dl.vat_rate) / 100.0
                                    ELSE 1.0
                                  END
                                * d.currency_rate
                            )::bigint
                        WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn') THEN
                            -ROUND(
                                (dl.quantity * dl.price_minor * (10000 - dl.discount_bps)) / 10000.0
                                * CASE
                                    WHEN d.vat_enabled AND NOT d.vat_included AND dl.vat_rate > 0
                                    THEN (100 + dl.vat_rate) / 100.0
                                    ELSE 1.0
                                  END
                                * d.currency_rate
                            )::bigint
                        ELSE 0 END
                    ), 0) AS revenue,
                    COALESCE(SUM(
                        CASE WHEN d.doc_type IN ('demand', 'retaildemand')
                             THEN dl.computed_cost_minor
                             WHEN d.doc_type IN ('salesreturn', 'retailsalesreturn')
                             THEN -dl.computed_cost_minor
                             ELSE 0 END
                    ), 0) AS cogs
                FROM documents AS d
                JOIN document_lines AS dl ON dl.tenant_id = d.tenant_id AND dl.document_id = d.id
                WHERE d.tenant_id = %s
                  AND d.applicable = TRUE
                  AND d.deleted_at IS NULL
                  AND d.doc_type IN ('demand', 'retaildemand', 'salesreturn', 'retailsalesreturn')
                  AND d.moment >= %s
                """,
                (tenant_id, since),
            )
            r = await cur.fetchone()
        rev = int(r["revenue"]) if r else 0
        cogs = int(r["cogs"]) if r else 0
        return {
            "revenue": str(minor_to_decimal(MinorMoney(rev))),
            "cogs": str(minor_to_decimal(MinorMoney(cogs))),
            "profit": str(minor_to_decimal(MinorMoney(rev - cogs))),
        }

    if tool_name == "list_orders":
        doc_type = str(arguments.get("doc_type", "customerorder"))
        if doc_type not in {"customerorder", "purchaseorder"}:
            raise BormoSkladError(
                f"Invalid doc_type for list_orders: {doc_type} "
                "(allowed: customerorder, purchaseorder)",
                code=4031,
            )
        async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT id, doc_type, doc_number, moment, applicable, sum_minor
                FROM documents
                WHERE tenant_id = %s AND doc_type = %s AND deleted_at IS NULL
                  AND (%s::uuid[] IS NULL OR warehouse_id IS NULL OR warehouse_id = ANY(%s::uuid[]))
                  AND (
                      %s::boolean = FALSE
                      OR shared = TRUE
                      OR department_id IS NULL
                      OR (%s::uuid IS NOT NULL AND department_id = %s::uuid)
                  )
                ORDER BY moment DESC
                LIMIT 50
                """,
                (
                    tenant_id,
                    doc_type,
                    allowed_warehouse_ids,
                    allowed_warehouse_ids,
                    actor_id is not None,
                    emp_department_id,
                    emp_department_id,
                ),
            )
            rows = await cur.fetchall()
        mask_purchase_sum = doc_type == "purchaseorder" and not can_view_cost
        return {
            "orders": [
                {
                    "id": str(r["id"]),
                    "doc_type": r["doc_type"],
                    "doc_number": r["doc_number"],
                    "applicable": r["applicable"],
                    "sum": (
                        "RESTRICTED: insufficient permissions (can_view_cost=False)"
                        if mask_purchase_sum
                        else str(minor_to_decimal(MinorMoney(int(r["sum_minor"]))))
                    ),
                }
                for r in rows
            ]
        }

    raise BormoSkladError(f"Unknown MCP tool: {tool_name}", code=4030)
