"""PDF & thermal label printing service wrapping `bormosklad_core.printing`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import bormosklad_core
import orjson
from psycopg.rows import dict_row

if TYPE_CHECKING:
    from psycopg import AsyncConnection


def _strip_cost(data: Any) -> Any:
    if isinstance(data, list):
        return [_strip_cost(x) for x in cast("list[Any]", data)]
    if isinstance(data, dict):
        return {
            k: _strip_cost(v)
            for k, v in cast("dict[str, Any]", data).items()
            if k not in ("computed_cost_minor", "buy_price_minor", "buyPrice", "cost", "margin")
        }
    return data


def render_document_pdf_bytes(
    template_name: str,
    document_data: dict[str, Any],
    *,
    can_view_cost: bool = True,
) -> bytes:
    """Render a primary document PDF, enforcing `can_view_cost` masking."""
    sanitized = document_data if can_view_cost else _strip_cost(document_data)
    resolved_template = "invoice" if template_name == "pricelist" else template_name
    data_json = orjson.dumps(sanitized, default=str).decode("utf-8")
    return bormosklad_core.render_document_pdf(resolved_template, data_json)


async def enrich_document_for_print(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc_data: dict[str, Any],
) -> dict[str, Any]:
    """Populate `organization_name`, `counterparty_name`, and `assortment_name` for PDF output."""
    enriched = dict(doc_data)
    org_id = enriched.get("organization_id")
    cp_id = enriched.get("counterparty_id")
    wh_id = enriched.get("warehouse_id")
    positions = list(cast("list[dict[str, Any]]", enriched.get("positions") or []))

    async with conn.cursor(row_factory=dict_row) as cur:
        if org_id is not None:
            await cur.execute(
                """
                SELECT name, inn, kpp, legal_address
                FROM organizations
                WHERE tenant_id = %s AND id = %s
                """,
                (tenant_id, UUID(str(org_id))),
            )
            org_row = await cur.fetchone()
            if org_row is not None:
                enriched["organization_name"] = str(org_row["name"])
                if org_row.get("inn"):
                    enriched["organization_inn"] = str(org_row["inn"])
                if org_row.get("kpp"):
                    enriched["organization_kpp"] = str(org_row["kpp"])
                if org_row.get("legal_address"):
                    enriched["organization_address"] = str(org_row["legal_address"])
        if cp_id is not None:
            await cur.execute(
                """
                SELECT name, inn, kpp, legal_address
                FROM counterparties
                WHERE tenant_id = %s AND id = %s
                """,
                (tenant_id, UUID(str(cp_id))),
            )
            cp_row = await cur.fetchone()
            if cp_row is not None:
                enriched["counterparty_name"] = str(cp_row["name"])
                if cp_row.get("inn"):
                    enriched["counterparty_inn"] = str(cp_row["inn"])
                if cp_row.get("kpp"):
                    enriched["counterparty_kpp"] = str(cp_row["kpp"])
                if cp_row.get("legal_address"):
                    enriched["counterparty_address"] = str(cp_row["legal_address"])
        if wh_id is not None:
            await cur.execute(
                "SELECT name FROM warehouses WHERE tenant_id = %s AND id = %s",
                (tenant_id, UUID(str(wh_id))),
            )
            wh_row = await cur.fetchone()
            if wh_row is not None:
                enriched["warehouse_name"] = str(wh_row["name"])
        item_ids = [UUID(str(p["assortment_id"])) for p in positions if p.get("assortment_id")]
        if item_ids:
            await cur.execute(
                """
                SELECT id, name, article, code
                FROM assortment
                WHERE tenant_id = %s AND id = ANY(%s)
                """,
                (tenant_id, item_ids),
            )
            meta = {str(r["id"]): r for r in await cur.fetchall()}
            enriched["positions"] = [
                {
                    **p,
                    "assortment_name": str(
                        meta[str(p.get("assortment_id"))]["name"]
                        if str(p.get("assortment_id")) in meta
                        else p.get("assortment_id", "")
                    ),
                    "sku": str(
                        meta[str(p.get("assortment_id"))].get("article")
                        or meta[str(p.get("assortment_id"))].get("code")
                        or "-"
                    )
                    if str(p.get("assortment_id")) in meta
                    else "-",
                }
                for p in positions
            ]
    return enriched
