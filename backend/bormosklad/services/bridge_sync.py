"""Cross-domain orchestrator for BormoStats Bridge (BormoBridge v1).

Coordinates catalog, inventory, costing, docs, finance, mrp, and integrations
without violating `import-linter` bounded-context isolation rules.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import time
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, cast
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx
import orjson
from psycopg.rows import dict_row

from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog import repository as catalog_repo
from bormosklad.modules.catalog.schemas import WarehouseCreate
from bormosklad.modules.docs import repository as docs_repo
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.integrations.bormostats_bridge.schemas import (
    BridgeErpDraftRequest,
    BridgeFboStockItem,
    BridgeOpexExpenseItem,
    BridgeRealizationReportPayload,
    BridgeSkuCogsItem,
    BridgeSkuLinkUpsert,
    BridgeSyncOptions,
)
from bormosklad.modules.integrations.bormostats_bridge.service import (
    compute_bridge_signature,
    extract_bridge_credentials,
    get_bridge_connection,
    list_bridge_sku_links,
    mark_bridge_sync_result,
    resolve_bridge_peer_target,
    upsert_bridge_sku_links,
    validate_bridge_peer_url,
)
from bormosklad.modules.inventory.repository import lock_stock_balances

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

_MINOR_SCALE = Decimal("10000")
_RUB_QUANT = Decimal("0.0001")
_OPEX_QUANT = Decimal("0.01")
_BRIDGE_PUSH_CHUNK_SIZE = 1000
_BRIDGE_HTTP_MAX_RETRIES = 3

_PROVIDER_TO_BRIDGE_MP: dict[str, str] = {
    "wildberries": "wb",
    "ozon": "ozon",
    "yandex_market": "ym",
}

_FBO_MIRROR_DEFS: dict[str, tuple[str, str]] = {
    "wb": ("Склад Wildberries (FBO)", "FBO-WB"),
    "ozon": ("Склад Ozon (FBO)", "FBO-OZON"),
    "ym": ("Склад Яндекс Маркет (FBO)", "FBO-YM"),
}


def minor_to_rub_decimal(minor: int, *, quant: Decimal = _RUB_QUANT) -> Decimal:
    """Convert `MinorMoney` (`1/10,000` ruble) to `Decimal` rubles without `float`."""
    return (Decimal(minor) / _MINOR_SCALE).quantize(quant, rounding=ROUND_HALF_UP)


async def auto_link_catalog_skus_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    peer_cards: Sequence[dict[str, Any]] | None = None,
) -> int:
    """Auto-link assortment items to marketplace offer_ids in `bridge_sku_links`."""
    links_to_upsert: dict[tuple[str, str], BridgeSkuLinkUpsert] = {}

    async with conn.cursor(row_factory=dict_row) as cur:
        # 1. Existing marketplace_channels + stock_sync_state mappings
        await cur.execute(
            """
            SELECT s.assortment_id, s.external_sku, mc.provider
            FROM stock_sync_state AS s
            JOIN marketplace_channels AS mc
              ON mc.tenant_id = s.tenant_id AND mc.id = s.channel_id
            WHERE s.tenant_id = %s
            """,
            (tenant_id,),
        )
        for row in await cur.fetchall():
            mp = _PROVIDER_TO_BRIDGE_MP.get(str(row["provider"]), "*")
            offer = str(row["external_sku"]).strip()
            if offer:
                links_to_upsert[(mp, offer)] = BridgeSkuLinkUpsert(
                    assortment_id=UUID(str(row["assortment_id"])),
                    offer_id=offer,
                    marketplace=mp,  # type: ignore[arg-type]
                    auto_linked=True,
                )

        # 2. Assortment items by article / code + barcodes index
        await cur.execute(
            """
            SELECT id, article, code, barcodes, weight_grams, volume_ml
            FROM assortment
            WHERE tenant_id = %s
              AND kind IN ('product', 'variant', 'bundle')
              AND archived = FALSE
            """,
            (tenant_id,),
        )
        assort_rows = await cur.fetchall()

    by_article_or_code: dict[str, UUID] = {}
    by_barcode: dict[str, UUID] = {}
    assort_meta: dict[UUID, dict[str, Any]] = {}

    for row in assort_rows:
        aid = UUID(str(row["id"]))
        assort_meta[aid] = row
        art = str(row["article"] or "").strip()
        code = str(row["code"] or "").strip()
        if art:
            by_article_or_code.setdefault(art, aid)
            links_to_upsert.setdefault(
                ("*", art),
                BridgeSkuLinkUpsert(
                    assortment_id=aid,
                    offer_id=art,
                    marketplace="*",
                    auto_linked=True,
                ),
            )
        elif code:
            by_article_or_code.setdefault(code, aid)
            links_to_upsert.setdefault(
                ("*", code),
                BridgeSkuLinkUpsert(
                    assortment_id=aid,
                    offer_id=code,
                    marketplace="*",
                    auto_linked=True,
                ),
            )
        if code:
            by_article_or_code.setdefault(code, aid)

        barcodes_raw = cast("list[Any]", row["barcodes"] or [])
        for bc in barcodes_raw:
            if isinstance(bc, dict):
                bc_dict = cast("dict[str, Any]", bc)
                bc_val = str(bc_dict.get("value", "")).strip()
            else:
                bc_val = str(bc).strip()
            if bc_val:
                by_barcode.setdefault(bc_val, aid)

    # 3. Peer cards from BormoStats (match by offer_id or barcode, enrich empty fields)
    if peer_cards:
        for card in peer_cards:
            offer = str(card.get("offer_id") or "").strip()
            if not offer:
                continue
            mp_raw = str(card.get("marketplace") or "*").strip().lower()
            mp = mp_raw if mp_raw in {"wb", "ozon", "ym", "*"} else "*"
            barcode = str(card.get("barcode") or "").strip()
            matched_aid = by_article_or_code.get(offer) or (
                by_barcode.get(barcode) if barcode else None
            )
            if matched_aid is None:
                continue
            ext_id = str(card.get("external_product_id") or "").strip() or None
            links_to_upsert[(mp, offer)] = BridgeSkuLinkUpsert(
                assortment_id=matched_aid,
                offer_id=offer,
                marketplace=mp,  # type: ignore[arg-type]
                external_product_id=ext_id,
                auto_linked=True,
            )
            meta = assort_meta.get(matched_aid)
            if meta is not None:
                w_g = int(card.get("weight_grams") or 0)
                v_ml = int(card.get("volume_ml") or 0)
                new_w = w_g if int(meta.get("weight_grams") or 0) == 0 and w_g > 0 else None
                new_v = v_ml if int(meta.get("volume_ml") or 0) == 0 and v_ml > 0 else None
                if new_w is not None or new_v is not None:
                    await conn.execute(
                        """
                        UPDATE assortment
                        SET weight_grams = COALESCE(%s, weight_grams),
                            volume_ml = COALESCE(%s, volume_ml),
                            updated_at = NOW()
                        WHERE tenant_id = %s AND id = %s
                        """,
                        (new_w, new_v, tenant_id, matched_aid),
                    )

    return await upsert_bridge_sku_links(conn, tenant_id, list(links_to_upsert.values()))


async def _compute_single_assortment_costs(
    conn: AsyncConnection,
    tenant_id: UUID,
    assortment_id: UUID,
    *,
    allowed_warehouse_ids: frozenset[UUID] | None = None,
    _visited: set[UUID] | None = None,
) -> tuple[MinorMoney, MinorMoney, Decimal, Decimal]:
    """Return `(accounting_cost_minor, replacement_cost_minor, available_qty, intransit_qty)`."""
    visited: set[UUID] = set() if _visited is None else set(_visited)
    if assortment_id in visited:
        return MinorMoney(0), MinorMoney(0), Decimal("0"), Decimal("0")
    visited.add(assortment_id)

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, kind, buy_price_minor, bundle_overhead_minor
            FROM assortment
            WHERE tenant_id = %s AND id = %s
            """,
            (tenant_id, assortment_id),
        )
        item = await cur.fetchone()
        if item is None:
            return MinorMoney(0), MinorMoney(0), Decimal("0"), Decimal("0")

        allowed_arr = list(allowed_warehouse_ids) if allowed_warehouse_ids is not None else None
        params_wh: tuple[Any, ...] = (tenant_id, assortment_id, allowed_arr, allowed_arr)

        await cur.execute(
            """
            SELECT
                COALESCE(SUM(sb.stock_qty), 0) AS stock_qty,
                COALESCE(SUM(sb.available_qty), 0) AS available_qty,
                COALESCE(SUM(sb.intransit_qty), 0) AS intransit_qty,
                COALESCE(SUM(sb.total_cost_minor), 0) AS total_cost_minor
            FROM stock_balances AS sb
            JOIN warehouses AS w
              ON w.tenant_id = sb.tenant_id AND w.id = sb.warehouse_id
            WHERE sb.tenant_id = %s
              AND sb.assortment_id = %s
              AND w.is_fbo_mirror IS FALSE
              AND w.archived IS FALSE
              AND (%s::uuid[] IS NULL OR w.id = ANY(%s))
            """,
            params_wh,
        )
        bal = await cur.fetchone()
        stock_qty = Decimal(str(bal["stock_qty"])) if bal else Decimal("0")
        avail_qty = Decimal(str(bal["available_qty"])) if bal else Decimal("0")
        intransit_qty = Decimal(str(bal["intransit_qty"])) if bal else Decimal("0")
        total_cost_minor = int(bal["total_cost_minor"]) if bal else 0

        buy_price_minor = int(item["buy_price_minor"] or 0)
        kind = str(item["kind"])

        if kind == "bundle":
            await cur.execute(
                """
                SELECT component_id, quantity
                FROM bundle_components
                WHERE tenant_id = %s AND bundle_id = %s
                """,
                (tenant_id, assortment_id),
            )
            comps = await cur.fetchall()
            comp_acc_sum = Decimal("0")
            comp_rep_sum = Decimal("0")
            for comp in comps:
                c_id = UUID(str(comp["component_id"]))
                c_qty = Decimal(str(comp["quantity"]))
                c_acc, c_rep, _, _ = await _compute_single_assortment_costs(
                    conn,
                    tenant_id,
                    c_id,
                    allowed_warehouse_ids=allowed_warehouse_ids,
                    _visited=visited,
                )
                comp_acc_sum += c_qty * Decimal(c_acc)
                comp_rep_sum += c_qty * Decimal(c_rep)
            overhead = Decimal(int(item["bundle_overhead_minor"] or 0))
            acc_minor = MinorMoney(
                int((comp_acc_sum + overhead).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            )
            rep_minor = MinorMoney(
                max(
                    acc_minor,
                    int((comp_rep_sum + overhead).quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
                )
            )
            return acc_minor, rep_minor, avail_qty, intransit_qty

        if stock_qty > Decimal("0"):
            acc_minor = MinorMoney(
                int(
                    (Decimal(total_cost_minor) / stock_qty).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )
            )
        else:
            # Fallback to latest active outward ledger entry
            await cur.execute(
                """
                SELECT sl.computed_cost_minor, sl.qty_delta
                FROM stock_ledger AS sl
                JOIN warehouses AS w
                  ON w.tenant_id = sl.tenant_id AND w.id = sl.warehouse_id
                WHERE sl.tenant_id = %s
                  AND sl.assortment_id = %s
                  AND sl.direction = -1
                  AND sl.is_active IS TRUE
                  AND sl.qty_delta <> 0
                  AND w.is_fbo_mirror IS FALSE
                  AND w.archived IS FALSE
                  AND (%s::uuid[] IS NULL OR w.id = ANY(%s))
                ORDER BY sl.moment DESC, sl.seq_id DESC
                LIMIT 1
                """,
                params_wh,
            )
            last_out = await cur.fetchone()
            if last_out is not None and Decimal(str(last_out["qty_delta"])) != Decimal("0"):
                unit_dec = abs(Decimal(int(last_out["computed_cost_minor"]))) / abs(
                    Decimal(str(last_out["qty_delta"]))
                )
                acc_minor = MinorMoney(int(unit_dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
            else:
                acc_minor = MinorMoney(buy_price_minor)

        # Replacement cost: newest open FIFO layer or latest inward ledger entry
        await cur.execute(
            """
            SELECT f.unit_cost_minor
            FROM fifo_cost_layers AS f
            JOIN warehouses AS w
              ON w.tenant_id = f.tenant_id AND w.id = f.warehouse_id
            WHERE f.tenant_id = %s
              AND f.assortment_id = %s
              AND f.remaining_qty > 0
              AND w.is_fbo_mirror IS FALSE
              AND w.archived IS FALSE
              AND (%s::uuid[] IS NULL OR w.id = ANY(%s))
            ORDER BY f.receipt_moment DESC, f.source_ledger_seq DESC
            LIMIT 1
            """,
            params_wh,
        )
        layer_row = await cur.fetchone()
        latest_inward_minor = int(layer_row["unit_cost_minor"]) if layer_row is not None else 0
        if latest_inward_minor == 0:
            await cur.execute(
                """
                SELECT sl.inward_unit_cost_minor
                FROM stock_ledger AS sl
                JOIN warehouses AS w
                  ON w.tenant_id = sl.tenant_id AND w.id = sl.warehouse_id
                WHERE sl.tenant_id = %s
                  AND sl.assortment_id = %s
                  AND sl.direction = 1
                  AND sl.is_active IS TRUE
                  AND sl.inward_unit_cost_minor IS NOT NULL
                  AND w.is_fbo_mirror IS FALSE
                  AND w.archived IS FALSE
                  AND (%s::uuid[] IS NULL OR w.id = ANY(%s))
                ORDER BY sl.moment DESC, sl.seq_id DESC
                LIMIT 1
                """,
                params_wh,
            )
            in_row = await cur.fetchone()
            if in_row is not None and in_row["inward_unit_cost_minor"] is not None:
                latest_inward_minor = int(in_row["inward_unit_cost_minor"])

        rep_minor = MinorMoney(max(acc_minor, latest_inward_minor, buy_price_minor))
        return acc_minor, rep_minor, avail_qty, intransit_qty


async def _batch_compute_non_bundle_costs(
    conn: AsyncConnection,
    tenant_id: UUID,
    assortment_ids: Sequence[UUID],
    *,
    allowed_warehouse_ids: frozenset[UUID] | None = None,
) -> tuple[dict[UUID, tuple[MinorMoney, MinorMoney, Decimal, Decimal]], set[UUID]]:
    """Batch-compute costs for non-bundle assortment IDs in 5 SQL queries (no N+1).

    Returns `(resolved_costs_by_id, bundle_ids)`.
    """
    unique_ids = list(dict.fromkeys(assortment_ids))
    if not unique_ids:
        return {}, set()

    allowed_arr = list(allowed_warehouse_ids) if allowed_warehouse_ids is not None else None
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, kind, buy_price_minor
            FROM assortment
            WHERE tenant_id = %s AND id = ANY(%s)
            """,
            (tenant_id, unique_ids),
        )
        assort_rows = {UUID(str(r["id"])): r for r in await cur.fetchall()}

        bundle_ids = {aid for aid, r in assort_rows.items() if str(r["kind"]) == "bundle"}
        non_bundle_ids = [aid for aid in unique_ids if aid in assort_rows and aid not in bundle_ids]
        if not non_bundle_ids:
            return {}, bundle_ids

        params = (tenant_id, non_bundle_ids, allowed_arr, allowed_arr)
        await cur.execute(
            """
            SELECT
                sb.assortment_id,
                COALESCE(SUM(sb.stock_qty), 0) AS stock_qty,
                COALESCE(SUM(sb.available_qty), 0) AS available_qty,
                COALESCE(SUM(sb.intransit_qty), 0) AS intransit_qty,
                COALESCE(SUM(sb.total_cost_minor), 0) AS total_cost_minor
            FROM stock_balances AS sb
            JOIN warehouses AS w
              ON w.tenant_id = sb.tenant_id AND w.id = sb.warehouse_id
            WHERE sb.tenant_id = %s
              AND sb.assortment_id = ANY(%s)
              AND w.is_fbo_mirror IS FALSE
              AND w.archived IS FALSE
              AND (%s::uuid[] IS NULL OR w.id = ANY(%s))
            GROUP BY sb.assortment_id
            """,
            params,
        )
        bal_by_id = {UUID(str(r["assortment_id"])): r for r in await cur.fetchall()}

        zero_stock_ids = [
            aid
            for aid in non_bundle_ids
            if Decimal(str(bal_by_id[aid]["stock_qty"])) <= Decimal("0")
            if aid in bal_by_id
        ] + [aid for aid in non_bundle_ids if aid not in bal_by_id]

        last_out_by_id: dict[UUID, dict[str, Any]] = {}
        if zero_stock_ids:
            await cur.execute(
                """
                SELECT DISTINCT ON (sl.assortment_id)
                    sl.assortment_id, sl.computed_cost_minor, sl.qty_delta
                FROM stock_ledger AS sl
                JOIN warehouses AS w
                  ON w.tenant_id = sl.tenant_id AND w.id = sl.warehouse_id
                WHERE sl.tenant_id = %s
                  AND sl.assortment_id = ANY(%s)
                  AND sl.direction = -1
                  AND sl.is_active IS TRUE
                  AND sl.qty_delta <> 0
                  AND w.is_fbo_mirror IS FALSE
                  AND w.archived IS FALSE
                  AND (%s::uuid[] IS NULL OR w.id = ANY(%s))
                ORDER BY sl.assortment_id, sl.moment DESC, sl.seq_id DESC
                """,
                (tenant_id, zero_stock_ids, allowed_arr, allowed_arr),
            )
            last_out_by_id = {UUID(str(r["assortment_id"])): r for r in await cur.fetchall()}

        await cur.execute(
            """
            SELECT DISTINCT ON (f.assortment_id)
                f.assortment_id, f.unit_cost_minor
            FROM fifo_cost_layers AS f
            JOIN warehouses AS w
              ON w.tenant_id = f.tenant_id AND w.id = f.warehouse_id
            WHERE f.tenant_id = %s
              AND f.assortment_id = ANY(%s)
              AND f.remaining_qty > 0
              AND w.is_fbo_mirror IS FALSE
              AND w.archived IS FALSE
              AND (%s::uuid[] IS NULL OR w.id = ANY(%s))
            ORDER BY f.assortment_id, f.receipt_moment DESC, f.source_ledger_seq DESC
            """,
            params,
        )
        fifo_by_id = {
            UUID(str(r["assortment_id"])): int(r["unit_cost_minor"]) for r in await cur.fetchall()
        }

        no_fifo_ids = [aid for aid in non_bundle_ids if fifo_by_id.get(aid, 0) == 0]
        inward_by_id: dict[UUID, int] = {}
        if no_fifo_ids:
            await cur.execute(
                """
                SELECT DISTINCT ON (sl.assortment_id)
                    sl.assortment_id, sl.inward_unit_cost_minor
                FROM stock_ledger AS sl
                JOIN warehouses AS w
                  ON w.tenant_id = sl.tenant_id AND w.id = sl.warehouse_id
                WHERE sl.tenant_id = %s
                  AND sl.assortment_id = ANY(%s)
                  AND sl.direction = 1
                  AND sl.is_active IS TRUE
                  AND sl.inward_unit_cost_minor IS NOT NULL
                  AND w.is_fbo_mirror IS FALSE
                  AND w.archived IS FALSE
                  AND (%s::uuid[] IS NULL OR w.id = ANY(%s))
                ORDER BY sl.assortment_id, sl.moment DESC, sl.seq_id DESC
                """,
                (tenant_id, no_fifo_ids, allowed_arr, allowed_arr),
            )
            inward_by_id = {
                UUID(str(r["assortment_id"])): int(r["inward_unit_cost_minor"])
                for r in await cur.fetchall()
                if r["inward_unit_cost_minor"] is not None
            }

    resolved: dict[UUID, tuple[MinorMoney, MinorMoney, Decimal, Decimal]] = {}
    for aid in non_bundle_ids:
        bal = bal_by_id.get(aid)
        stock_qty = Decimal(str(bal["stock_qty"])) if bal else Decimal("0")
        avail_qty = Decimal(str(bal["available_qty"])) if bal else Decimal("0")
        intransit_qty = Decimal(str(bal["intransit_qty"])) if bal else Decimal("0")
        total_cost_minor = int(bal["total_cost_minor"]) if bal else 0
        buy_price_minor = int(assort_rows[aid]["buy_price_minor"] or 0)

        if stock_qty > Decimal("0"):
            acc_minor = MinorMoney(
                int(
                    (Decimal(total_cost_minor) / stock_qty).quantize(
                        Decimal("1"), rounding=ROUND_HALF_UP
                    )
                )
            )
        else:
            last_out = last_out_by_id.get(aid)
            if last_out is not None and Decimal(str(last_out["qty_delta"])) != Decimal("0"):
                unit_dec = abs(Decimal(int(last_out["computed_cost_minor"]))) / abs(
                    Decimal(str(last_out["qty_delta"]))
                )
                acc_minor = MinorMoney(int(unit_dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))
            else:
                acc_minor = MinorMoney(buy_price_minor)

        latest_inward_minor = fifo_by_id.get(aid, 0) or inward_by_id.get(aid, 0)
        rep_minor = MinorMoney(max(acc_minor, latest_inward_minor, buy_price_minor))
        resolved[aid] = (acc_minor, rep_minor, avail_qty, intransit_qty)

    return resolved, bundle_ids


async def compute_bridge_sku_cogs_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    assortment_ids: Sequence[UUID] | None = None,
    allowed_warehouse_ids: frozenset[UUID] | None = None,
    effective_day: date | None = None,
) -> list[BridgeSkuCogsItem]:
    """Compute FIFO/AVCO accounting and replacement costs for linked SKUs."""
    links = await list_bridge_sku_links(conn, tenant_id)
    if assortment_ids is not None:
        filter_set = set(assortment_ids)
        links = [lnk for lnk in links if lnk.assortment_id in filter_set]

    day_val = effective_day or datetime.now(UTC).date()
    all_aids = list(dict.fromkeys(lnk.assortment_id for lnk in links))
    cost_cache, _bundle_ids = await _batch_compute_non_bundle_costs(
        conn,
        tenant_id,
        all_aids,
        allowed_warehouse_ids=allowed_warehouse_ids,
    )
    items: list[BridgeSkuCogsItem] = []

    for lnk in links:
        if lnk.assortment_id not in cost_cache:
            cost_cache[lnk.assortment_id] = await _compute_single_assortment_costs(
                conn,
                tenant_id,
                lnk.assortment_id,
                allowed_warehouse_ids=allowed_warehouse_ids,
            )
        acc_minor, rep_minor, avail_qty, intransit_qty = cost_cache[lnk.assortment_id]
        items.append(
            BridgeSkuCogsItem(
                assortment_id=lnk.assortment_id,
                offer_id=lnk.offer_id,
                marketplace=lnk.marketplace,
                accounting_unit_cost_minor=acc_minor,
                replacement_unit_cost_minor=rep_minor,
                cost_price_rub=minor_to_rub_decimal(acc_minor),
                replacement_cost_rub=minor_to_rub_decimal(rep_minor),
                erp_available_qty=avail_qty,
                erp_intransit_qty=intransit_qty,
                effective_day=day_val,
            )
        )
    return items


async def _get_or_create_fbo_mirror_warehouse(
    conn: AsyncConnection,
    tenant_id: UUID,
    marketplace: str,
) -> UUID:
    name, code = _FBO_MIRROR_DEFS[marketplace]
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id FROM warehouses
            WHERE tenant_id = %s AND is_fbo_mirror IS TRUE AND code = %s
            LIMIT 1
            """,
            (tenant_id, code),
        )
        row = await cur.fetchone()
        if row is not None:
            return UUID(str(row["id"]))
    created = await catalog_repo.insert_warehouse(
        conn,
        tenant_id,
        WarehouseCreate(name=name, code=code, is_fbo_mirror=True),
    )
    return created.id


async def _resolve_offer_assortment_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    marketplace: str,
    offer_id: str,
) -> UUID | None:
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT assortment_id
            FROM bridge_sku_links
            WHERE tenant_id = %s AND offer_id = %s AND marketplace IN (%s, '*')
            ORDER BY CASE WHEN marketplace = %s THEN 0 ELSE 1 END
            LIMIT 1
            """,
            (tenant_id, offer_id, marketplace, marketplace),
        )
        row = await cur.fetchone()
        if row is not None:
            return UUID(str(row["assortment_id"]))
        await cur.execute(
            """
            SELECT id FROM assortment
            WHERE tenant_id = %s AND (article = %s OR code = %s) AND archived = FALSE
            LIMIT 1
            """,
            (tenant_id, offer_id, offer_id),
        )
        a_row = await cur.fetchone()
        return UUID(str(a_row["id"])) if a_row is not None else None


async def sync_fbo_mirror_stocks_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    items: Sequence[BridgeFboStockItem],
) -> dict[str, Any]:
    """Mirror FBO stock quantities into virtual `is_fbo_mirror=True` warehouses."""
    conn_rec = await get_bridge_connection(conn, tenant_id)
    if conn_rec is not None:
        opts = BridgeSyncOptions.model_validate(conn_rec.sync_options_json)
        if not opts.sync_fbo_stocks:
            return {"status": "skipped_by_option", "updated": 0}

    wh_by_mp: dict[str, UUID] = {}
    updates: dict[tuple[UUID, UUID], Qty] = {}

    unique_offers = sorted({item.offer_id for item in items if item.offer_id})
    link_map: dict[tuple[str, str], UUID] = {}
    fallback_map: dict[str, UUID] = {}
    if unique_offers:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT marketplace, offer_id, assortment_id
                FROM bridge_sku_links
                WHERE tenant_id = %s AND offer_id = ANY(%s)
                """,
                (tenant_id, unique_offers),
            )
            for row in await cur.fetchall():
                link_map[(str(row["marketplace"]), str(row["offer_id"]))] = UUID(
                    str(row["assortment_id"])
                )
            await cur.execute(
                """
                SELECT id, article, code
                FROM assortment
                WHERE tenant_id = %s
                  AND archived = FALSE
                  AND (article = ANY(%s) OR code = ANY(%s))
                """,
                (tenant_id, unique_offers, unique_offers),
            )
            for row in await cur.fetchall():
                aid_val = UUID(str(row["id"]))
                art = str(row["article"] or "").strip()
                code = str(row["code"] or "").strip()
                if art:
                    fallback_map.setdefault(art, aid_val)
                if code:
                    fallback_map.setdefault(code, aid_val)

    for item in items:
        if item.marketplace not in wh_by_mp:
            wh_by_mp[item.marketplace] = await _get_or_create_fbo_mirror_warehouse(
                conn, tenant_id, item.marketplace
            )
        wh_id = wh_by_mp[item.marketplace]
        aid = (
            link_map.get((item.marketplace, item.offer_id))
            or link_map.get(("*", item.offer_id))
            or fallback_map.get(item.offer_id)
        )
        if aid is None:
            continue
        key = (wh_id, aid)
        updates[key] = Qty(updates.get(key, Decimal("0")) + item.stock_qty)

    incoming_count = len(updates)
    zeroed_count = 0
    if wh_by_mp:
        wh_ids = list(wh_by_mp.values())
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT warehouse_id, assortment_id
                FROM stock_balances
                WHERE tenant_id = %s
                  AND warehouse_id = ANY(%s)
                  AND stock_qty <> 0
                """,
                (tenant_id, wh_ids),
            )
            for row in await cur.fetchall():
                stale_key = (UUID(str(row["warehouse_id"])), UUID(str(row["assortment_id"])))
                if stale_key not in updates:
                    updates[stale_key] = Qty(Decimal("0"))
                    zeroed_count += 1

    if not updates:
        return {"status": "ok", "updated": 0, "zeroed": 0}

    sorted_keys = sorted(updates.keys(), key=lambda pair: (str(pair[0]), str(pair[1])))
    await lock_stock_balances(conn, tenant_id, sorted_keys)

    now = datetime.now(UTC)
    wh_ids_arr = [wh_id for wh_id, _ in sorted_keys]
    aids_arr = [aid for _, aid in sorted_keys]
    qtys_arr = [updates[(wh_id, aid)] for wh_id, aid in sorted_keys]
    await conn.execute(
        """
        INSERT INTO stock_balances (
            tenant_id, warehouse_id, assortment_id,
            stock_qty, reserve_qty, intransit_qty, total_cost_minor, last_moment
        )
        SELECT %s, u.wh_id, u.aid, u.qty, 0, 0, 0, %s
        FROM unnest(%s::uuid[], %s::uuid[], %s::numeric[]) AS u(wh_id, aid, qty)
        ON CONFLICT (tenant_id, warehouse_id, assortment_id)
        DO UPDATE SET
            stock_qty = EXCLUDED.stock_qty,
            last_moment = EXCLUDED.last_moment
        """,
        (tenant_id, now, wh_ids_arr, aids_arr, qtys_arr),
    )

    return {"status": "ok", "updated": incoming_count, "zeroed": zeroed_count}


async def import_bridge_realization_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: BridgeRealizationReportPayload,
) -> dict[str, Any]:
    """Idempotently post a `commissionreportin` document from a BormoStats realization report."""
    from bormosklad.services.posting import create_document_in_tx

    conn_rec = await get_bridge_connection(conn, tenant_id)
    if conn_rec is not None:
        opts = BridgeSyncOptions.model_validate(conn_rec.sync_options_json)
        if not opts.sync_realization:
            return {"status": "skipped_by_option"}

    sync_id = uuid5(
        NAMESPACE_URL,
        f"bormobridge-realization:{tenant_id}:{payload.marketplace}:{payload.account_id}:{payload.period_key}",
    )
    existing = await docs_repo.get_document_by_sync_id(
        conn, tenant_id, "commissionreportin", sync_id
    )
    if existing is not None:
        return {
            "status": "already_imported",
            "document_id": str(existing.id),
            "sync_id": str(sync_id),
        }

    async with conn.cursor(row_factory=dict_row) as cur:
        org_id = payload.organization_id
        if org_id is None:
            await cur.execute(
                """
                SELECT id FROM organizations
                WHERE tenant_id = %s AND archived = FALSE
                ORDER BY updated_at ASC
                LIMIT 1
                """,
                (tenant_id,),
            )
            org_row = await cur.fetchone()
            if org_row is None:
                raise ValueError("No active organization found for tenant")
            org_id = UUID(str(org_row["id"]))

        provider_name = {
            "wb": "wildberries",
            "ozon": "ozon",
            "ym": "yandex_market",
        }[payload.marketplace]
        await cur.execute(
            """
            SELECT warehouse_id FROM marketplace_channels
            WHERE tenant_id = %s AND provider = %s AND enabled = TRUE
            LIMIT 1
            """,
            (tenant_id, provider_name),
        )
        ch_row = await cur.fetchone()
        if ch_row is not None:
            warehouse_id = UUID(str(ch_row["warehouse_id"]))
        else:
            await cur.execute(
                """
                SELECT id FROM warehouses
                WHERE tenant_id = %s AND is_fbo_mirror IS FALSE AND archived = FALSE
                ORDER BY id ASC
                LIMIT 1
                """,
                (tenant_id,),
            )
            wh_row = await cur.fetchone()
            if wh_row is None:
                raise ValueError("No active non-FBO warehouse found for tenant")
            warehouse_id = UUID(str(wh_row["id"]))

        cp_id = payload.counterparty_id
        if cp_id is None:
            mp_cp_name = {
                "wb": "Wildberries (Маркетплейс)",
                "ozon": "Ozon (Маркетплейс)",
                "ym": "Яндекс Маркет (Маркетплейс)",
            }[payload.marketplace]
            await cur.execute(
                """
                SELECT id FROM counterparties
                WHERE tenant_id = %s AND name = %s AND archived = FALSE
                LIMIT 1
                """,
                (tenant_id, mp_cp_name),
            )
            cp_row = await cur.fetchone()
            if cp_row is not None:
                cp_id = UUID(str(cp_row["id"]))
            else:
                cp_id = uuid7()
                await cur.execute(
                    """
                    INSERT INTO counterparties (id, tenant_id, name, company_type, archived)
                    VALUES (%s, %s, %s, 'legal', FALSE)
                    """,
                    (cp_id, tenant_id, mp_cp_name),
                )

    doc_lines: list[DocumentLineCreate] = []
    return_lines: list[dict[str, Any]] = []
    total_commission_minor = 0
    total_logistics_minor = 0
    for ln in payload.lines:
        aid = await _resolve_offer_assortment_id(
            conn, tenant_id, payload.marketplace, ln.external_sku
        )
        if aid is None:
            continue
        total_commission_minor += int(ln.commission_minor)
        total_logistics_minor += int(ln.logistics_minor)
        net_qty = ln.qty_sold - ln.qty_returned
        if net_qty <= 0:
            if ln.qty_returned > 0:
                return_lines.append(
                    {
                        "assortment_id": str(aid),
                        "external_sku": ln.external_sku,
                        "qty_sold": str(ln.qty_sold),
                        "qty_returned": str(ln.qty_returned),
                        "net_return_qty": str(abs(net_qty)),
                    }
                )
            continue
        # Unit price is derived from gross sales divided by gross qty_sold (not net_qty),
        # preventing artificial price inflation when returns are present in the same period.
        denom = ln.qty_sold if ln.qty_sold > 0 else net_qty
        unit_price_minor = MinorMoney(
            int(
                (Decimal(int(ln.gross_sales_minor)) / denom).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
        )
        doc_lines.append(
            DocumentLineCreate(
                assortment_id=aid,
                quantity=Qty(net_qty),
                price_minor=unit_price_minor,
            )
        )

    if not doc_lines:
        raise ValueError("No matching assortment SKUs found in realization report lines")

    doc_moment = datetime(
        payload.doc_date.year,
        payload.doc_date.month,
        payload.doc_date.day,
        23,
        59,
        59,
        tzinfo=UTC,
    )
    doc_attrs: dict[str, Any] = {
        "marketplace": payload.marketplace,
        "account_id": payload.account_id,
        "period_key": payload.period_key,
        "commission_minor": total_commission_minor,
        "logistics_minor": total_logistics_minor,
    }
    if return_lines:
        doc_attrs["return_lines"] = return_lines
    doc = await create_document_in_tx(
        conn,
        tenant_id,
        DocumentCreate(
            doc_type="commissionreportin",
            doc_number=f"BB-{payload.marketplace.upper()}-{payload.period_key}",
            moment=doc_moment,
            applicable=True,
            organization_id=org_id,
            counterparty_id=cp_id,
            warehouse_id=warehouse_id,
            overhead_minor=MinorMoney(total_commission_minor + total_logistics_minor),
            attributes_json=doc_attrs,
            sync_id=sync_id,
            positions=doc_lines,
        ),
        disable_webhooks=True,
    )
    return {
        "status": "imported",
        "document_id": str(doc.id),
        "sync_id": str(sync_id),
        "lines_count": len(doc.positions),
    }


async def build_bridge_opex_payload_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    updated_since: datetime | None = None,
    payment_ids: Sequence[UUID] | None = None,
    include_deleted: bool = False,
) -> list[BridgeOpexExpenseItem]:
    """Export outgoing OPEX payments (`include_in_mp_pnl = TRUE`), optionally with tombstones."""
    dt_from = (
        datetime(date_from.year, date_from.month, date_from.day, tzinfo=UTC)
        if date_from is not None
        else None
    )
    dt_to = (
        datetime(date_to.year, date_to.month, date_to.day, 23, 59, 59, tzinfo=UTC)
        if date_to is not None
        else None
    )
    pids_arr = list(payment_ids) if payment_ids else None
    emit_tombstones = include_deleted or (pids_arr is not None)

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT
                fl.id,
                fl.doc_number,
                fl.moment,
                fl.amount_minor,
                fl.purpose,
                fl.applicable,
                fl.is_active,
                COALESCE(pa.include_in_mp_pnl, TRUE) AS include_in_mp_pnl,
                COALESCE(pa.name, 'Прочие операционные расходы') AS article_name
            FROM finance_ledger AS fl
            LEFT JOIN payment_articles AS pa
              ON pa.tenant_id = fl.tenant_id AND pa.id = fl.article_id
            WHERE fl.tenant_id = %s
              AND fl.doc_type IN ('paymentout', 'cashout')
              AND (
                  %s IS TRUE
                  OR (
                      fl.applicable IS TRUE
                      AND fl.is_active IS TRUE
                      AND COALESCE(pa.include_in_mp_pnl, TRUE) IS TRUE
                  )
              )
              AND (%s::timestamptz IS NULL OR fl.moment >= %s)
              AND (%s::timestamptz IS NULL OR fl.moment <= %s)
              AND (%s::timestamptz IS NULL OR fl.created_at >= %s)
              AND (%s::uuid[] IS NULL OR fl.id = ANY(%s))
            ORDER BY fl.moment ASC, fl.id ASC
            """,
            (
                tenant_id,
                emit_tombstones,
                dt_from,
                dt_from,
                dt_to,
                dt_to,
                updated_since,
                updated_since,
                pids_arr,
                pids_arr,
            ),
        )
        rows = await cur.fetchall()

    out: list[BridgeOpexExpenseItem] = []
    for row in rows:
        moment_dt = row["moment"]
        assert isinstance(moment_dt, datetime)
        exp_date = moment_dt.astimezone(UTC).date().isoformat()
        is_deleted = not (
            bool(row["applicable"]) and bool(row["is_active"]) and bool(row["include_in_mp_pnl"])
        )
        amount_rub = (
            Decimal("0.00")
            if is_deleted
            else minor_to_rub_decimal(int(row["amount_minor"]), quant=_OPEX_QUANT)
        )
        purpose = str(row["purpose"] or "").strip()
        doc_num = str(row["doc_number"])
        out.append(
            BridgeOpexExpenseItem(
                external_ref=f"sklad_{row['id']}",
                category=str(row["article_name"]),
                amount_rub=amount_rub,
                expense_date=exp_date,
                month=exp_date[:7],
                description=purpose or f"Документ {doc_num}",
                is_deleted=is_deleted,
            )
        )
    return out


async def create_erp_draft_from_bridge_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: BridgeErpDraftRequest,
) -> dict[str, Any]:
    """Create an unposted purchaseorder/move or MRP productiontask from BormoStats."""
    from bormosklad.services.posting import create_document_in_tx

    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id FROM organizations
            WHERE tenant_id = %s AND archived = FALSE
            ORDER BY updated_at ASC
            LIMIT 1
            """,
            (tenant_id,),
        )
        org_row = await cur.fetchone()
        if org_row is None:
            raise ValueError("No active organization found for tenant")
        org_id = UUID(str(org_row["id"]))

        wh_id = payload.warehouse_id
        if wh_id is None:
            await cur.execute(
                """
                SELECT id FROM warehouses
                WHERE tenant_id = %s AND is_fbo_mirror IS FALSE AND archived = FALSE
                ORDER BY id ASC
                LIMIT 1
                """,
                (tenant_id,),
            )
            wh_row = await cur.fetchone()
            if wh_row is None:
                raise ValueError("No active warehouse found for tenant")
            wh_id = UUID(str(wh_row["id"]))

    if payload.draft_type == "productiontask":
        first = payload.lines[0]
        plan_id_raw = first.get("plan_id")
        if plan_id_raw is None:
            raise ValueError("productiontask draft requires plan_id in lines[0]")
        plan_id = UUID(str(plan_id_raw))
        volume = Decimal(str(first.get("quantity", "1")))
        target_wh = payload.target_wh_id or wh_id
        task_id = uuid7()
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                INSERT INTO production_tasks (
                    id, tenant_id, plan_id, warehouse_id, target_wh_id, organization_id, volume
                ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (task_id, tenant_id, plan_id, wh_id, target_wh, org_id, volume),
            )
        return {"status": "created", "draft_type": "productiontask", "id": str(task_id)}

    doc_lines: list[DocumentLineCreate] = []
    for ln in payload.lines:
        raw_aid = str(ln.get("assortment_id") or "").strip()
        if raw_aid:
            aid = UUID(raw_aid)
        else:
            offer_id = str(ln.get("offer_id") or "").strip()
            resolved_aid = await _resolve_offer_assortment_id(conn, tenant_id, "*", offer_id)
            if resolved_aid is None:
                raise ValueError(f"Assortment not found for offer_id={offer_id}")
            aid = resolved_aid
        qty_val = Decimal(str(ln.get("quantity", "1")))
        price_minor = MinorMoney(int(ln.get("price_minor", 0)))
        doc_lines.append(
            DocumentLineCreate(
                assortment_id=aid,
                quantity=Qty(qty_val),
                price_minor=price_minor,
            )
        )

    doc = await create_document_in_tx(
        conn,
        tenant_id,
        DocumentCreate(
            doc_type=payload.draft_type,
            doc_number=f"BB-{payload.draft_type.upper()}-{uuid7().hex[:8]}",
            applicable=False,
            organization_id=org_id,
            counterparty_id=payload.counterparty_id,
            warehouse_id=wh_id,
            target_wh_id=payload.target_wh_id,
            positions=doc_lines,
        ),
        disable_webhooks=True,
    )
    return {
        "status": "created",
        "draft_type": payload.draft_type,
        "id": str(doc.id),
        "applicable": doc.applicable,
    }


async def maybe_enqueue_bridge_sku_sync(
    conn: AsyncConnection,
    tenant_id: UUID,
    assortment_ids: Sequence[UUID],
) -> None:
    """Enqueue `integrations.bridge_push_cogs` in-tx if BormoStats bridge is ACTIVE."""
    if not assortment_ids:
        return
    conn_rec = await get_bridge_connection(conn, tenant_id)
    if conn_rec is None or conn_rec.status != "ACTIVE":
        return
    opts = BridgeSyncOptions.model_validate(conn_rec.sync_options_json)
    if not (opts.sync_cogs or opts.sync_supply_planning):
        return

    affected: set[UUID] = set(assortment_ids)
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT DISTINCT bundle_id
            FROM bundle_components
            WHERE tenant_id = %s AND component_id = ANY(%s)
            """,
            (tenant_id, list(affected)),
        )
        for row in await cur.fetchall():
            affected.add(UUID(str(row[0])))

    sorted_ids = [str(a) for a in sorted(affected, key=str)]
    batch_hash = hashlib.sha256(",".join(sorted_ids).encode("ascii")).hexdigest()[:16]

    await enqueue_task(
        conn,
        queue_name="integrations",
        task_name="integrations.bridge_push_cogs",
        args={
            "tenant_id": str(tenant_id),
            "assortment_ids": sorted_ids,
        },
        lock=f"bridge_cogs:{tenant_id}",
        queueing_lock=f"bridge_cogs:{tenant_id}:{batch_hash}",
    )


async def maybe_enqueue_bridge_opex_sync(
    conn: AsyncConnection,
    tenant_id: UUID,
    payment_ids: Sequence[UUID],
) -> None:
    """Enqueue `integrations.bridge_push_opex` in-tx if BormoStats bridge is ACTIVE."""
    if not payment_ids:
        return
    conn_rec = await get_bridge_connection(conn, tenant_id)
    if conn_rec is None or conn_rec.status != "ACTIVE":
        return
    opts = BridgeSyncOptions.model_validate(conn_rec.sync_options_json)
    if not opts.sync_opex_expenses:
        return

    sorted_pids = [str(p) for p in sorted(set(payment_ids), key=str)]
    batch_hash = hashlib.sha256(",".join(sorted_pids).encode("ascii")).hexdigest()[:16]

    await enqueue_task(
        conn,
        queue_name="integrations",
        task_name="integrations.bridge_push_opex",
        args={
            "tenant_id": str(tenant_id),
            "payment_ids": sorted_pids,
        },
        lock=f"bridge_opex:{tenant_id}",
        queueing_lock=f"bridge_opex:{tenant_id}:{batch_hash}",
    )


def build_bridge_peer_headers(
    hmac_secret: str,
    peer_api_key: str,
    body: bytes,
    *,
    organization_id: str | None = None,
) -> dict[str, str]:
    ts = int(time.time())
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if organization_id:
        headers["X-Organization-Id"] = organization_id
    if hmac_secret:
        nonce = secrets.token_hex(16)
        headers["X-BormoBridge-Timestamp"] = str(ts)
        headers["X-Bridge-Nonce"] = nonce
        headers["X-BormoBridge-Signature"] = compute_bridge_signature(
            hmac_secret, ts, body, nonce=nonce
        )
    if peer_api_key:
        headers["X-API-Key"] = peer_api_key
        headers["Authorization"] = f"Bearer {peer_api_key}"
    return headers


async def post_bridge_chunks_to_peer(
    peer_url: str,
    endpoint_path: str,
    organization_id: str,
    serialized_items: list[dict[str, Any]],
    *,
    hmac_secret: str,
    peer_api_key: str,
    chunk_size: int = _BRIDGE_PUSH_CHUNK_SIZE,
    max_retries: int = _BRIDGE_HTTP_MAX_RETRIES,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """POST items to BormoStats in bounded chunks with retry/backoff on transient failures."""
    if transport is None:
        target_base, orig_host, host_hdr = await resolve_bridge_peer_target(peer_url)
    else:
        target_base, orig_host, host_hdr = peer_url.rstrip("/"), "", ""
    async with httpx.AsyncClient(
        timeout=15.0, transport=transport, follow_redirects=False
    ) as client:
        for offset in range(0, len(serialized_items), chunk_size):
            chunk = serialized_items[offset : offset + chunk_size]
            body = orjson.dumps(
                {
                    "organization_id": organization_id,
                    "items": chunk,
                }
            )
            last_exc: Exception | None = None
            for attempt in range(max_retries):
                headers = build_bridge_peer_headers(
                    hmac_secret,
                    peer_api_key,
                    body,
                    organization_id=organization_id,
                )
                req_ext: dict[str, Any] = {}
                if orig_host:
                    headers["Host"] = host_hdr
                    req_ext["sni_hostname"] = orig_host
                try:
                    resp = await client.post(
                        f"{target_base}{endpoint_path}",
                        content=body,
                        headers=headers,
                        extensions=req_ext or None,
                    )
                    if resp.status_code >= 500 and attempt < max_retries - 1:
                        last_exc = httpx.HTTPStatusError(
                            f"Peer returned {resp.status_code}",
                            request=resp.request,
                            response=resp,
                        )
                        await asyncio.sleep(0.5 * (2**attempt))
                        continue
                    resp.raise_for_status()
                    last_exc = None
                    break
                except (httpx.TransportError, httpx.TimeoutException) as exc:
                    last_exc = exc
                    if attempt < max_retries - 1:
                        await asyncio.sleep(0.5 * (2**attempt))
                        continue
                    raise
            if last_exc is not None:
                raise last_exc


async def push_bridge_cogs_to_peer(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    assortment_ids: Sequence[UUID] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[int, bool]:
    """Compute COGS and push to BormoStats if ACTIVE and `sync_cogs` enabled."""
    conn_rec = await get_bridge_connection(conn, tenant_id)
    if conn_rec is None or conn_rec.status != "ACTIVE":
        return 0, False
    opts = BridgeSyncOptions.model_validate(conn_rec.sync_options_json)
    if not opts.sync_cogs:
        return 0, False

    items = await compute_bridge_sku_cogs_in_tx(conn, tenant_id, assortment_ids=assortment_ids)
    if not items:
        return 0, False

    peer_url = await validate_bridge_peer_url(conn_rec.peer_base_url)
    creds = extract_bridge_credentials(conn_rec)
    hmac_secret = str(creds.get("hmac_secret") or "")
    peer_api_key = str(creds.get("peer_api_key") or "")
    serialized = [item.model_dump(mode="json") for item in items]

    try:
        await post_bridge_chunks_to_peer(
            peer_url,
            "/api/v1/bridge/cogs",
            conn_rec.peer_organization_id,
            serialized,
            hmac_secret=hmac_secret,
            peer_api_key=peer_api_key,
            transport=transport,
        )
        await mark_bridge_sync_result(conn, tenant_id, last_error=None)
        return len(items), True
    except Exception as exc:
        await mark_bridge_sync_result(conn, tenant_id, last_error=str(exc)[:500])
        return len(items), False


async def push_bridge_opex_to_peer(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    payment_ids: Sequence[UUID] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> tuple[int, bool]:
    """Compute OPEX items and push to BormoStats if ACTIVE and `sync_opex_expenses` enabled."""
    conn_rec = await get_bridge_connection(conn, tenant_id)
    if conn_rec is None or conn_rec.status != "ACTIVE":
        return 0, False
    opts = BridgeSyncOptions.model_validate(conn_rec.sync_options_json)
    if not opts.sync_opex_expenses:
        return 0, False

    items = await build_bridge_opex_payload_in_tx(conn, tenant_id, payment_ids=payment_ids)
    if not items:
        return 0, False

    peer_url = await validate_bridge_peer_url(conn_rec.peer_base_url)
    creds = extract_bridge_credentials(conn_rec)
    hmac_secret = str(creds.get("hmac_secret") or "")
    peer_api_key = str(creds.get("peer_api_key") or "")
    serialized = [item.model_dump(mode="json") for item in items]

    try:
        await post_bridge_chunks_to_peer(
            peer_url,
            "/api/v1/bridge/opex",
            conn_rec.peer_organization_id,
            serialized,
            hmac_secret=hmac_secret,
            peer_api_key=peer_api_key,
            transport=transport,
        )
        await mark_bridge_sync_result(conn, tenant_id, last_error=None)
        return len(items), True
    except Exception as exc:
        await mark_bridge_sync_result(conn, tenant_id, last_error=str(exc)[:500])
        return len(items), False


async def fetch_peer_catalog_cards_with_pool(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    """Fetch marketplace catalog cards from BormoStats for PIM enrichment (HTTP outside PG tx)."""
    from bormosklad.core.db import tenant_tx

    async with tenant_tx(pool, tenant_id) as conn:
        conn_rec = await get_bridge_connection(conn, tenant_id)
        if conn_rec is None or conn_rec.status != "ACTIVE":
            return []
        opts = BridgeSyncOptions.model_validate(conn_rec.sync_options_json)
        if not opts.sync_pim_catalog:
            return []
        peer_url = await validate_bridge_peer_url(conn_rec.peer_base_url)
        creds = extract_bridge_credentials(conn_rec)
        org_id = conn_rec.peer_organization_id

    hmac_secret = str(creds.get("hmac_secret") or "")
    peer_api_key = str(creds.get("peer_api_key") or "")
    headers = build_bridge_peer_headers(hmac_secret, peer_api_key, b"", organization_id=org_id)
    try:
        if transport is None:
            target_base, orig_host, host_hdr = await resolve_bridge_peer_target(peer_url)
            headers["Host"] = host_hdr
            req_ext: dict[str, Any] | None = {"sni_hostname": orig_host}
        else:
            target_base = peer_url.rstrip("/")
            req_ext = None
        async with httpx.AsyncClient(
            timeout=15.0, transport=transport, follow_redirects=False
        ) as client:
            resp = await client.get(
                f"{target_base}/api/v1/bridge/catalog-cards",
                headers=headers,
                extensions=req_ext,
            )
            resp.raise_for_status()
            data: Any = resp.json()
        if isinstance(data, dict):
            data_dict = cast("dict[str, Any]", data)
            raw_items = cast("list[Any]", data_dict.get("items") or [])
        elif isinstance(data, list):
            raw_items = cast("list[Any]", data)
        else:
            raw_items = []
        return [cast("dict[str, Any]", item) for item in raw_items if isinstance(item, dict)]
    except Exception:
        return []


async def push_bridge_cogs_with_pool(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    assortment_ids: Sequence[UUID] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    raise_on_error: bool = False,
) -> tuple[int, bool]:
    """Compute COGS in a short tx, push over HTTP outside PostgreSQL tx, then record status."""
    from bormosklad.core.db import tenant_tx

    async with tenant_tx(pool, tenant_id) as conn:
        conn_rec = await get_bridge_connection(conn, tenant_id)
        if conn_rec is None or conn_rec.status != "ACTIVE":
            return 0, False
        opts = BridgeSyncOptions.model_validate(conn_rec.sync_options_json)
        if not opts.sync_cogs:
            return 0, False
        items = await compute_bridge_sku_cogs_in_tx(conn, tenant_id, assortment_ids=assortment_ids)
        if not items:
            return 0, False
        peer_url = await validate_bridge_peer_url(conn_rec.peer_base_url)
        creds = extract_bridge_credentials(conn_rec)
        org_id = conn_rec.peer_organization_id
        serialized = [item.model_dump(mode="json") for item in items]

    hmac_secret = str(creds.get("hmac_secret") or "")
    peer_api_key = str(creds.get("peer_api_key") or "")
    err_msg: str | None = None
    caught: Exception | None = None
    try:
        await post_bridge_chunks_to_peer(
            peer_url,
            "/api/v1/bridge/cogs",
            org_id,
            serialized,
            hmac_secret=hmac_secret,
            peer_api_key=peer_api_key,
            transport=transport,
        )
    except Exception as exc:
        err_msg = str(exc)[:500]
        caught = exc

    async with tenant_tx(pool, tenant_id) as conn:
        await mark_bridge_sync_result(conn, tenant_id, last_error=err_msg)

    if caught is not None and raise_on_error:
        raise caught
    return len(serialized), err_msg is None


async def push_bridge_opex_with_pool(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    payment_ids: Sequence[UUID] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    raise_on_error: bool = False,
) -> tuple[int, bool]:
    """Compute OPEX in a short tx, push over HTTP outside PostgreSQL tx, then record status."""
    from bormosklad.core.db import tenant_tx

    async with tenant_tx(pool, tenant_id) as conn:
        conn_rec = await get_bridge_connection(conn, tenant_id)
        if conn_rec is None or conn_rec.status != "ACTIVE":
            return 0, False
        opts = BridgeSyncOptions.model_validate(conn_rec.sync_options_json)
        if not opts.sync_opex_expenses:
            return 0, False
        items = await build_bridge_opex_payload_in_tx(conn, tenant_id, payment_ids=payment_ids)
        if not items:
            return 0, False
        peer_url = await validate_bridge_peer_url(conn_rec.peer_base_url)
        creds = extract_bridge_credentials(conn_rec)
        org_id = conn_rec.peer_organization_id
        serialized = [item.model_dump(mode="json") for item in items]

    hmac_secret = str(creds.get("hmac_secret") or "")
    peer_api_key = str(creds.get("peer_api_key") or "")
    err_msg: str | None = None
    caught: Exception | None = None
    try:
        await post_bridge_chunks_to_peer(
            peer_url,
            "/api/v1/bridge/opex",
            org_id,
            serialized,
            hmac_secret=hmac_secret,
            peer_api_key=peer_api_key,
            transport=transport,
        )
    except Exception as exc:
        err_msg = str(exc)[:500]
        caught = exc

    async with tenant_tx(pool, tenant_id) as conn:
        await mark_bridge_sync_result(conn, tenant_id, last_error=err_msg)

    if caught is not None and raise_on_error:
        raise caught
    return len(serialized), err_msg is None
