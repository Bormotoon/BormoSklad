"""Marketplace realization report import (commissionreportin) & FBS 2.0 assembly pipeline."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

import bormosklad_core
import sqlalchemy as sa
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.integrations.marketplaces.state_table import fbs_shipments_table

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from bormosklad.modules.integrations.marketplaces.adapters import MarketplaceRealizationLine

FbsStatus = Literal["OPEN", "PACKED", "SHIPPED", "CANCELLED"]


class FbsShipmentCreate(BaseModel):
    channel_id: UUID
    external_supply_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=255)
    order_doc_ids: list[UUID] = Field(default_factory=list)


class FbsShipmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    channel_id: UUID
    external_supply_id: str
    name: str
    status: FbsStatus
    order_doc_ids: list[UUID]
    sgtin_map_json: dict[str, list[str]]
    sticker_zpl: str | None
    created_at: datetime
    updated_at: datetime


class RealizationImportResult(BaseModel):
    document_id: UUID
    doc_number: str
    lines_imported: int
    total_commission_minor: MinorMoney
    total_logistics_minor: MinorMoney


async def create_fbs_shipment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: FbsShipmentCreate,
) -> FbsShipmentRead:
    sid = uuid7()
    now = datetime.now(UTC)
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(fbs_shipments_table)
            .values(
                id=sid,
                tenant_id=tenant_id,
                channel_id=payload.channel_id,
                external_supply_id=payload.external_supply_id,
                name=payload.name,
                status="OPEN",
                order_doc_ids=payload.order_doc_ids,
                sgtin_map_json=Jsonb({}),
                sticker_zpl=None,
                created_at=now,
                updated_at=now,
            )
            .returning(*fbs_shipments_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return FbsShipmentRead.model_validate(row)


async def list_fbs_shipments(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    channel_id: UUID | None = None,
) -> list[FbsShipmentRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(fbs_shipments_table).where(fbs_shipments_table.c.tenant_id == tenant_id)
        if channel_id is not None:
            stmt = stmt.where(fbs_shipments_table.c.channel_id == channel_id)
        stmt = stmt.order_by(fbs_shipments_table.c.created_at.desc())
        rows = await fetch_all_sa(conn, stmt)
    return [FbsShipmentRead.model_validate(r) for r in rows]


async def bind_fbs_sgtin(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    shipment_id: UUID,
    *,
    order_doc_id: UUID,
    sgtin_codes: Sequence[str],
) -> FbsShipmentRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        existing = await fetch_one_sa(
            conn,
            sa.select(fbs_shipments_table).where(
                fbs_shipments_table.c.tenant_id == tenant_id,
                fbs_shipments_table.c.id == shipment_id,
            ),
        )
        if existing is None:
            return None
        sgtin_map: dict[str, list[str]] = dict(existing["sgtin_map_json"] or {})
        key = str(order_doc_id)
        merged: list[str] = list(
            dict.fromkeys([*(sgtin_map.get(key) or []), *[str(c) for c in sgtin_codes]])
        )
        sgtin_map[key] = merged
        order_ids = list(existing["order_doc_ids"] or [])
        if order_doc_id not in order_ids:
            order_ids.append(order_doc_id)
        row = await fetch_one_sa(
            conn,
            sa.update(fbs_shipments_table)
            .where(
                fbs_shipments_table.c.tenant_id == tenant_id,
                fbs_shipments_table.c.id == shipment_id,
            )
            .values(
                order_doc_ids=order_ids,
                sgtin_map_json=Jsonb(sgtin_map),
                updated_at=datetime.now(UTC),
            )
            .returning(*fbs_shipments_table.c),
        )
    return FbsShipmentRead.model_validate(row) if row else None


async def generate_fbs_shipment_zpl(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    shipment_id: UUID,
) -> FbsShipmentRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        existing = await fetch_one_sa(
            conn,
            sa.select(fbs_shipments_table).where(
                fbs_shipments_table.c.tenant_id == tenant_id,
                fbs_shipments_table.c.id == shipment_id,
            ),
        )
        if existing is None:
            return None
        zpl_text = bormosklad_core.build_zpl_label(
            str(existing["name"]),
            str(existing["external_supply_id"]),
            f"Orders: {len(existing['order_doc_ids'] or [])}",
            "gs1_128",
            203,
            58,
            40,
        )
        next_status = "PACKED" if existing["status"] == "OPEN" else str(existing["status"])
        row = await fetch_one_sa(
            conn,
            sa.update(fbs_shipments_table)
            .where(
                fbs_shipments_table.c.tenant_id == tenant_id,
                fbs_shipments_table.c.id == shipment_id,
            )
            .values(
                sticker_zpl=zpl_text,
                status=next_status,
                updated_at=datetime.now(UTC),
            )
            .returning(*fbs_shipments_table.c),
        )
    return FbsShipmentRead.model_validate(row) if row else None


async def import_marketplace_realization_report(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    channel_id: UUID,
    doc_number: str,
    lines: Sequence[MarketplaceRealizationLine],
    organization_id: UUID,
    counterparty_id: UUID | None = None,
    create_commission_doc_cb: Callable[[AsyncConnection, UUID, dict[str, Any]], Awaitable[UUID]],
) -> RealizationImportResult:
    """Resolve SKUs for `channel_id` and create a posted `commissionreportin` document."""
    async with tenant_tx(pool, tenant_id) as conn:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT warehouse_id FROM marketplace_channels WHERE tenant_id = %s AND id = %s",
                (tenant_id, channel_id),
            )
            ch_row = await cur.fetchone()
            if ch_row is None:
                raise ValueError(f"Marketplace channel {channel_id} not found")
            warehouse_id = UUID(str(ch_row["warehouse_id"]))

            await cur.execute(
                """
                SELECT external_sku, assortment_id
                FROM stock_sync_state
                WHERE tenant_id = %s AND channel_id = %s
                """,
                (tenant_id, channel_id),
            )
            sku_map: dict[str, UUID] = {
                str(r["external_sku"]): UUID(str(r["assortment_id"])) for r in await cur.fetchall()
            }

            positions_payload: list[dict[str, Any]] = []
            total_comm = 0
            total_log = 0
            for ln in lines:
                if ln.qty_sold <= 0:
                    continue
                assort_id = sku_map.get(ln.external_sku)
                if assort_id is None:
                    await cur.execute(
                        """
                        SELECT id FROM assortment
                        WHERE tenant_id = %s AND (article = %s OR code = %s)
                        LIMIT 1
                        """,
                        (tenant_id, ln.external_sku, ln.external_sku),
                    )
                    a_row = await cur.fetchone()
                    if a_row is None:
                        continue
                    assort_id = UUID(str(a_row["id"]))

                unit_price_minor = int(
                    (Decimal(int(ln.gross_sales_minor)) / ln.qty_sold).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )
                total_comm += int(ln.commission_minor)
                total_log += int(ln.logistics_minor)
                positions_payload.append(
                    {
                        "assortment_id": assort_id,
                        "quantity": ln.qty_sold,
                        "price_minor": MinorMoney(unit_price_minor),
                    }
                )

        doc_payload: dict[str, Any] = {
            "doc_type": "commissionreportin",
            "doc_number": doc_number,
            "applicable": True,
            "organization_id": organization_id,
            "counterparty_id": counterparty_id,
            "warehouse_id": warehouse_id,
            "overhead_minor": MinorMoney(total_comm + total_log),
            "attributes_json": {
                "channel_id": str(channel_id),
                "commission_minor": total_comm,
                "logistics_minor": total_log,
            },
            "positions": positions_payload,
        }
        doc_id = await create_commission_doc_cb(conn, tenant_id, doc_payload)

    return RealizationImportResult(
        document_id=doc_id,
        doc_number=doc_number,
        lines_imported=len(positions_payload),
        total_commission_minor=MinorMoney(total_comm),
        total_logistics_minor=MinorMoney(total_log),
    )
