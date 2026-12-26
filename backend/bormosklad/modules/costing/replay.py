"""Batch Rust replay service for backdated `costing.repost_sku`."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

import bormosklad_core
from psycopg.rows import dict_row

from bormosklad.core.money import QTY_SCALE, MinorMoney, qty_to_scaled_int, scaled_int_to_qty
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.costing.checkpoints import find_clean_checkpoint_before

if TYPE_CHECKING:
    from psycopg import AsyncConnection

_EPOCH_DATE = date(1970, 1, 1)
_EPOCH_DT = datetime(1970, 1, 1, tzinfo=UTC)


def _dt_to_micros(dt: datetime) -> int:
    delta = dt.astimezone(UTC) - _EPOCH_DT
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _micros_to_dt(micros: int) -> datetime:
    return datetime.fromtimestamp(0, tz=UTC) + timedelta(microseconds=micros)


async def replay_sku_from_checkpoint(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    cascade_depth: int = 0,
) -> int:
    """Replay active `stock_ledger` movements via `bormosklad_core` and batch-update PG18.

    Caller MUST hold `tenant_tx` and `FOR UPDATE` on `(warehouse_id, assortment_id)`
    in `stock_balances`. Returns number of replayed ledger rows.
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT t.costing_method, a.tracking_type, sb.recalc_from, sb.recalc_version,
                   w.is_fbo_mirror
            FROM tenants AS t
            JOIN assortment AS a ON a.tenant_id = t.id AND a.id = %s
            JOIN warehouses AS w ON w.tenant_id = t.id AND w.id = %s
            JOIN stock_balances AS sb
              ON sb.tenant_id = t.id
             AND sb.warehouse_id = w.id
             AND sb.assortment_id = a.id
            WHERE t.id = %s
            """,
            (assortment_id, warehouse_id, tenant_id),
        )
        meta = await cur.fetchone()
        if meta is None or bool(meta.get("is_fbo_mirror")):
            return 0

        costing_method: str = meta["costing_method"]
        tracking_type: str = meta["tracking_type"]
        recalc_from: datetime | None = meta["recalc_from"]

        checkpoint = (
            await find_clean_checkpoint_before(
                conn, tenant_id, warehouse_id, assortment_id, recalc_from
            )
            if recalc_from is not None
            else None
        )

        cutoff_moment = checkpoint.cutoff_moment if checkpoint is not None else _EPOCH_DT
        cutoff_seq_id = checkpoint.cutoff_seq_id if checkpoint is not None else 0

        await cur.execute(
            """
            SELECT
                sl.seq_id,
                sl.doc_line_id,
                sl.orig_doc_line_id,
                sl.doc_type,
                sl.moment,
                sl.direction,
                sl.qty_delta,
                sl.inward_unit_cost_minor,
                sl.inward_total_cost_minor,
                sl.computed_cost_minor AS prev_computed_cost_minor,
                sl.lot_id,
                lot.expiry_date
            FROM stock_ledger AS sl
            LEFT JOIN assortment AS lot
              ON lot.tenant_id = sl.tenant_id AND lot.id = sl.lot_id
            WHERE sl.tenant_id = %s
              AND sl.warehouse_id = %s
              AND sl.assortment_id = %s
              AND sl.is_active = TRUE
              AND (sl.moment, sl.seq_id) > (%s, %s)
            ORDER BY sl.moment ASC, sl.seq_id ASC
            """,
            (tenant_id, warehouse_id, assortment_id, cutoff_moment, cutoff_seq_id),
        )
        ledger_rows = await cur.fetchall()

        init_last_outward_unit_cost_minor = 0
        if checkpoint is not None:
            cp_last_uc = int(checkpoint.last_outward_unit_cost_minor or 0)
            if cp_last_uc > 0:
                init_last_outward_unit_cost_minor = cp_last_uc
            else:
                await cur.execute(
                    """
                    SELECT computed_cost_minor, qty_delta
                    FROM stock_ledger
                    WHERE tenant_id = %s
                      AND warehouse_id = %s
                      AND assortment_id = %s
                      AND is_active = TRUE
                      AND direction = -1
                      AND has_negative_cost = FALSE
                      AND qty_delta > 0
                      AND (moment, seq_id) <= (%s, %s)
                    ORDER BY moment DESC, seq_id DESC
                    LIMIT 1
                    """,
                    (tenant_id, warehouse_id, assortment_id, cutoff_moment, cutoff_seq_id),
                )
                last_out_row = await cur.fetchone()
                if last_out_row is not None:
                    out_qty_scaled = qty_to_scaled_int(Decimal(last_out_row["qty_delta"]))
                    if out_qty_scaled > 0:
                        init_last_outward_unit_cost_minor = (
                            int(last_out_row["computed_cost_minor"]) * QTY_SCALE
                        ) // out_qty_scaled

    lot_by_seq: dict[int, UUID | None] = {}
    init_qty_by_seq: dict[int, Decimal] = {}
    if checkpoint is not None:
        for layer in checkpoint.open_layers_state:
            lseq = int(layer["layer_seq"])
            raw_lot = layer.get("lot_id")
            lot_by_seq[lseq] = UUID(str(raw_lot)) if raw_lot is not None else None
            init_scaled = layer.get("initial_qty_scaled")
            init_qty_by_seq[lseq] = scaled_int_to_qty(
                int(init_scaled if init_scaled is not None else layer["remaining_qty_scaled"])
            )

    if not ledger_rows:
        await conn.execute(
            """
            DELETE FROM fifo_cost_layers
            WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
            """,
            (tenant_id, warehouse_id, assortment_id),
        )
        if checkpoint is not None and checkpoint.open_layers_state:
            layer_ids = [uuid7() for _ in checkpoint.open_layers_state]
            layer_seqs = [int(layer["layer_seq"]) for layer in checkpoint.open_layers_state]
            layer_lots = [lot_by_seq.get(seq) for seq in layer_seqs]
            layer_moments = [
                _micros_to_dt(int(layer["receipt_ts_micros"]))
                for layer in checkpoint.open_layers_state
            ]
            layer_init_qtys = [
                init_qty_by_seq.get(seq, scaled_int_to_qty(int(layer["remaining_qty_scaled"])))
                for seq, layer in zip(layer_seqs, checkpoint.open_layers_state, strict=True)
            ]
            layer_rem_qtys = [
                scaled_int_to_qty(int(layer["remaining_qty_scaled"]))
                for layer in checkpoint.open_layers_state
            ]
            layer_costs = [int(layer["unit_cost_minor"]) for layer in checkpoint.open_layers_state]
            layer_init_costs = [
                (qty_to_scaled_int(init_q) * unit_c) // QTY_SCALE
                for init_q, unit_c in zip(layer_init_qtys, layer_costs, strict=True)
            ]
            layer_rem_costs = [
                int(layer["remaining_cost_minor"])
                if layer.get("remaining_cost_minor") is not None
                else (int(layer["remaining_qty_scaled"]) * int(layer["unit_cost_minor"]))
                // 1_000_000
                for layer in checkpoint.open_layers_state
            ]
            layer_expiries = [
                (_EPOCH_DATE + timedelta(days=int(layer["expiry_date_days"])))
                if layer.get("expiry_date_days") is not None
                else None
                for layer in checkpoint.open_layers_state
            ]
            await conn.execute(
                """
                INSERT INTO fifo_cost_layers (
                    id, tenant_id, warehouse_id, assortment_id, lot_id, expiry_date,
                    source_ledger_seq, receipt_moment, initial_qty, remaining_qty,
                    unit_cost_minor, initial_cost_minor, remaining_cost_minor
                )
                SELECT
                    v.id, %s, %s, %s, v.lot_id, v.expiry_date,
                    v.seq_id, v.moment, v.init_qty, v.rem_qty,
                    v.unit_cost, v.init_cost, v.rem_cost
                FROM unnest(
                    %s::uuid[], %s::uuid[], %s::date[], %s::bigint[], %s::timestamptz[],
                    %s::numeric(18,6)[], %s::numeric(18,6)[],
                    %s::bigint[], %s::bigint[], %s::bigint[]
                ) AS v(
                    id, lot_id, expiry_date, seq_id, moment,
                    init_qty, rem_qty, unit_cost, init_cost, rem_cost
                )
                """,
                (
                    tenant_id,
                    warehouse_id,
                    assortment_id,
                    layer_ids,
                    layer_lots,
                    layer_expiries,
                    layer_seqs,
                    layer_moments,
                    layer_init_qtys,
                    layer_rem_qtys,
                    layer_costs,
                    layer_init_costs,
                    layer_rem_costs,
                ),
            )
        bal_qty = checkpoint.balance_qty if checkpoint is not None else Decimal("0")
        bal_cost = checkpoint.balance_cost_minor if checkpoint is not None else MinorMoney(0)
        last_mom = (
            checkpoint.cutoff_moment
            if checkpoint is not None and checkpoint.cutoff_seq_id > 0
            else None
        )
        await conn.execute(
            """
            UPDATE stock_balances
            SET
                stock_qty = %s,
                total_cost_minor = %s,
                last_moment = %s,
                recalc_from = NULL
            WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
            """,
            (bal_qty, bal_cost, last_mom, tenant_id, warehouse_id, assortment_id),
        )
        await conn.execute(
            """
            DELETE FROM monthly_cost_checkpoints
            WHERE tenant_id = %s
              AND warehouse_id = %s
              AND assortment_id = %s
              AND is_dirty = TRUE
            """,
            (tenant_id, warehouse_id, assortment_id),
        )
        return 0

    initial_layers: list[bormosklad_core.CostLayerInput] = []
    if checkpoint is not None:
        for layer in checkpoint.open_layers_state:
            initial_layers.append(
                bormosklad_core.CostLayerInput(
                    layer_seq=int(layer["layer_seq"]),
                    receipt_ts_micros=int(layer["receipt_ts_micros"]),
                    remaining_qty_scaled=int(layer["remaining_qty_scaled"]),
                    unit_cost_minor=int(layer["unit_cost_minor"]),
                    expiry_date_days=(
                        int(layer["expiry_date_days"])
                        if layer.get("expiry_date_days") is not None
                        else None
                    ),
                    remaining_cost_minor=(
                        int(layer["remaining_cost_minor"])
                        if layer.get("remaining_cost_minor") is not None
                        else None
                    ),
                )
            )

    moves: list[bormosklad_core.LedgerMoveInput] = []
    line_ids_by_seq: dict[int, UUID] = {}
    orig_line_ids: set[UUID] = set()
    prev_move_out_cost_by_seq: dict[int, int] = {}
    net_qty_delta = Decimal("0")

    for r in ledger_rows:
        seq_id = int(r["seq_id"])
        line_ids_by_seq[seq_id] = r["doc_line_id"]
        orig_line_ids.add(r["orig_doc_line_id"] or r["doc_line_id"])
        if r["doc_type"] == "move" and int(r["direction"]) == -1:
            prev_move_out_cost_by_seq[seq_id] = int(r["prev_computed_cost_minor"] or 0)
        lot_by_seq[seq_id] = r["lot_id"]
        qty = Decimal(r["qty_delta"])
        init_qty_by_seq[seq_id] = qty
        direction = int(r["direction"])
        net_qty_delta += qty if direction == 1 else -qty
        exp_date: date | None = r["expiry_date"]
        exp_days = (exp_date - _EPOCH_DATE).days if exp_date is not None else None
        moves.append(
            bormosklad_core.LedgerMoveInput(
                seq_id=seq_id,
                moment_micros=_dt_to_micros(r["moment"]),
                direction=direction,
                qty_scaled=qty_to_scaled_int(qty),
                inward_unit_cost_minor=(
                    int(r["inward_unit_cost_minor"])
                    if r["inward_unit_cost_minor"] is not None
                    else None
                ),
                is_sales_return=(r["doc_type"] in ("salesreturn", "retailsalesreturn")),
                expiry_date_days=exp_days,
                inward_total_cost_minor=(
                    int(r["inward_total_cost_minor"])
                    if r["inward_total_cost_minor"] is not None
                    else None
                ),
            )
        )

    # Single batch call into Rust (GIL released).
    init_deficit = (
        max(0, -qty_to_scaled_int(checkpoint.balance_qty)) if checkpoint is not None else 0
    )
    if costing_method == "AVCO":
        init_qty = qty_to_scaled_int(checkpoint.balance_qty) if checkpoint is not None else 0
        init_cost = int(checkpoint.balance_cost_minor) if checkpoint is not None else 0
        replay = bormosklad_core.replay_avco_batch(
            init_qty,
            init_cost,
            moves,
            init_last_outward_unit_cost_minor,
        )
    elif tracking_type == "LOT":
        replay = bormosklad_core.replay_fefo_batch(
            initial_layers,
            moves,
            init_deficit,
            init_last_outward_unit_cost_minor,
        )
    else:
        replay = bormosklad_core.replay_fifo_batch(
            initial_layers,
            moves,
            init_deficit,
            init_last_outward_unit_cost_minor,
        )

    seq_ids = [seq for seq, _, _ in replay.line_costs]
    costs = [cost for _, cost, _ in replay.line_costs]
    neg_flags = [neg for _, _, neg in replay.line_costs]
    doc_line_ids = [line_ids_by_seq[seq] for seq in seq_ids]

    # Batch-update stock_ledger and document_lines via UNNEST.
    await conn.execute(
        """
        UPDATE stock_ledger AS sl
        SET
            computed_cost_minor = v.cost_minor,
            has_negative_cost = v.has_neg
        FROM unnest(%s::bigint[], %s::bigint[], %s::boolean[]) AS v(seq_id, cost_minor, has_neg)
        WHERE sl.tenant_id = %s AND sl.seq_id = v.seq_id
        """,
        (seq_ids, costs, neg_flags, tenant_id),
    )
    # Direct lines (non-bundle / non-split)
    await conn.execute(
        """
        UPDATE document_lines AS dl
        SET
            computed_cost_minor = v.cost_minor,
            has_negative_cost = v.has_neg
        FROM unnest(%s::uuid[], %s::bigint[], %s::boolean[]) AS v(line_id, cost_minor, has_neg)
        WHERE dl.tenant_id = %s AND dl.id = v.line_id
        """,
        (doc_line_ids, costs, neg_flags, tenant_id),
    )
    # Aggregated bundle/split lines mapped via stock_ledger.orig_doc_line_id
    if orig_line_ids:
        await conn.execute(
            """
            UPDATE document_lines AS dl
            SET
                computed_cost_minor = COALESCE((
                    SELECT SUM(sl.computed_cost_minor)
                    FROM stock_ledger AS sl
                    WHERE sl.tenant_id = dl.tenant_id
                      AND sl.is_active = TRUE
                      AND sl.orig_doc_line_id = dl.id
                      AND (sl.doc_type <> 'move' OR sl.direction = 1)
                ), 0) + COALESCE((
                    SELECT CASE WHEN a.kind = 'bundle' AND a.bundle_overhead_minor > 0
                                THEN (
                                    (ROUND(dl.quantity * 1000000)::bigint
                                     * a.bundle_overhead_minor) / 1000000
                                )
                                ELSE 0 END
                    FROM assortment AS a
                    WHERE a.tenant_id = dl.tenant_id AND a.id = dl.assortment_id
                ), 0),
                has_negative_cost = COALESCE((
                    SELECT BOOL_OR(sl.has_negative_cost)
                    FROM stock_ledger AS sl
                    WHERE sl.tenant_id = dl.tenant_id
                      AND sl.is_active = TRUE
                      AND sl.orig_doc_line_id = dl.id
                ), FALSE)
            WHERE dl.tenant_id = %s
              AND dl.id = ANY(%s::uuid[])
              AND EXISTS (
                  SELECT 1 FROM stock_ledger AS sl
                  WHERE sl.tenant_id = dl.tenant_id
                    AND sl.is_active = TRUE
                    AND sl.orig_doc_line_id = dl.id
              )
            """,
            (tenant_id, list(orig_line_ids)),
        )

    # Cascade cost changes on `move` outward rows to paired inward target_wh_id ledger rows.
    changed_move_seqs = [
        (seq, cost)
        for seq, cost, _ in replay.line_costs
        if seq in prev_move_out_cost_by_seq and prev_move_out_cost_by_seq[seq] != cost
    ]
    if changed_move_seqs:
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT
                    in_sl.seq_id AS in_seq_id,
                    in_sl.warehouse_id AS target_wh_id,
                    in_sl.assortment_id,
                    in_sl.moment,
                    in_sl.qty_delta,
                    COALESCE(in_sl.orig_doc_line_id, in_sl.doc_line_id) AS orig_line_id,
                    v.new_out_cost,
                    COALESCE(dl.allocated_overhead_minor, 0) AS ovh
                FROM stock_ledger AS in_sl
                JOIN unnest(%s::bigint[], %s::bigint[]) AS v(out_seq, new_out_cost)
                  ON in_sl.linked_ledger_seq = v.out_seq
                LEFT JOIN document_lines AS dl
                  ON dl.tenant_id = in_sl.tenant_id
                 AND dl.id = COALESCE(in_sl.orig_doc_line_id, in_sl.doc_line_id)
                WHERE in_sl.tenant_id = %s
                  AND in_sl.is_active = TRUE
                  AND in_sl.direction = 1
                ORDER BY in_sl.seq_id ASC
                """,
                (
                    [s for s, _ in changed_move_seqs],
                    [c for _, c in changed_move_seqs],
                    tenant_id,
                ),
            )
            paired_rows = await cur.fetchall()

        # Allocate dl.allocated_overhead_minor across sibling components of the same orig_line_id
        by_orig: dict[UUID, list[dict[str, Any]]] = {}
        for pr in paired_rows:
            by_orig.setdefault(pr["orig_line_id"], []).append(pr)

        cascade_targets: dict[tuple[UUID, UUID], datetime] = {}
        for sibs in by_orig.values():
            total_ovh = int(sibs[0]["ovh"])
            if total_ovh != 0 and len(sibs) > 1:
                weights = [max(0, int(s["new_out_cost"])) for s in sibs]
                if sum(weights) == 0:
                    weights = [max(1, qty_to_scaled_int(Decimal(s["qty_delta"]))) for s in sibs]
                ovh_shares = bormosklad_core.allocate_overhead_largest_remainder(total_ovh, weights)
            else:
                ovh_shares = [total_ovh] * len(sibs)

            for pr, share_ovh in zip(sibs, ovh_shares, strict=True):
                qty_scaled = qty_to_scaled_int(Decimal(pr["qty_delta"]))
                total_in_cost = int(pr["new_out_cost"]) + share_ovh
                new_unit = (total_in_cost * QTY_SCALE) // qty_scaled if qty_scaled > 0 else 0
                await conn.execute(
                    """
                    UPDATE stock_ledger
                    SET inward_unit_cost_minor = %s,
                        inward_total_cost_minor = %s
                    WHERE tenant_id = %s AND seq_id = %s
                    """,
                    (new_unit, total_in_cost, tenant_id, pr["in_seq_id"]),
                )
                key = (pr["target_wh_id"], pr["assortment_id"])
                mom: datetime = pr["moment"]
                if key not in cascade_targets or mom < cascade_targets[key]:
                    cascade_targets[key] = mom

        # Enqueue follow-up repost_sku without locking target_wh_id (prevents AB-BA deadlock).
        if cascade_depth >= 16:
            import logging

            logging.getLogger(__name__).warning(
                "move cascade depth limit (%d) reached for tenant=%s wh=%s sku=%s; stopping",
                cascade_depth,
                tenant_id,
                warehouse_id,
                assortment_id,
            )
        else:
            for (t_wh, t_sku), mom in cascade_targets.items():
                await conn.execute(
                    """
                    UPDATE stock_balances
                    SET recalc_from = COALESCE(LEAST(recalc_from, %s), %s),
                        recalc_version = recalc_version + 1
                    WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                    """,
                    (mom, mom, tenant_id, t_wh, t_sku),
                )
                lock_key = f"repost:{tenant_id}:{t_wh}:{t_sku}"
                await enqueue_task(
                    conn,
                    queue_name="costing",
                    task_name="costing.repost_sku",
                    args={
                        "tenant_id": str(tenant_id),
                        "warehouse_id": str(t_wh),
                        "assortment_id": str(t_sku),
                        "recalc_from": mom.isoformat(),
                        "cascade_depth": cascade_depth + 1,
                    },
                    lock=lock_key,
                    queueing_lock=lock_key,
                )

    # Rebuild open FIFO/FEFO layers from Rust replay output.
    await conn.execute(
        """
        DELETE FROM fifo_cost_layers
        WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
        """,
        (tenant_id, warehouse_id, assortment_id),
    )
    if replay.remaining_layers:
        layer_ids = [uuid7() for _ in replay.remaining_layers]
        layer_seqs = [layer.layer_seq for layer in replay.remaining_layers]
        layer_lots = [lot_by_seq.get(seq) for seq in layer_seqs]
        layer_moments = [
            _micros_to_dt(layer.receipt_ts_micros) for layer in replay.remaining_layers
        ]
        layer_init_qtys = [
            init_qty_by_seq.get(layer.layer_seq, scaled_int_to_qty(layer.remaining_qty_scaled))
            for layer in replay.remaining_layers
        ]
        layer_qtys = [
            scaled_int_to_qty(layer.remaining_qty_scaled) for layer in replay.remaining_layers
        ]
        layer_costs = [layer.unit_cost_minor for layer in replay.remaining_layers]
        layer_init_costs = [
            (qty_to_scaled_int(init_q) * unit_c) // QTY_SCALE
            for init_q, unit_c in zip(layer_init_qtys, layer_costs, strict=True)
        ]
        layer_rem_costs = [
            int(layer.remaining_cost_minor)
            if layer.remaining_cost_minor is not None
            else (layer.remaining_qty_scaled * layer.unit_cost_minor) // 1_000_000
            for layer in replay.remaining_layers
        ]
        layer_expiries = [
            (_EPOCH_DATE + timedelta(days=layer.expiry_date_days))
            if layer.expiry_date_days is not None
            else None
            for layer in replay.remaining_layers
        ]
        await conn.execute(
            """
            INSERT INTO fifo_cost_layers (
                id, tenant_id, warehouse_id, assortment_id, lot_id, expiry_date,
                source_ledger_seq, receipt_moment, initial_qty, remaining_qty,
                unit_cost_minor, initial_cost_minor, remaining_cost_minor
            )
            SELECT
                v.id, %s, %s, %s, v.lot_id, v.expiry_date,
                v.seq_id, v.moment, v.init_qty, v.rem_qty,
                v.unit_cost, v.init_cost, v.rem_cost
            FROM unnest(
                %s::uuid[], %s::uuid[], %s::date[], %s::bigint[], %s::timestamptz[],
                %s::numeric(18,6)[], %s::numeric(18,6)[],
                %s::bigint[], %s::bigint[], %s::bigint[]
            ) AS v(
                id, lot_id, expiry_date, seq_id, moment,
                init_qty, rem_qty, unit_cost, init_cost, rem_cost
            )
            """,
            (
                tenant_id,
                warehouse_id,
                assortment_id,
                layer_ids,
                layer_lots,
                layer_expiries,
                layer_seqs,
                layer_moments,
                layer_init_qtys,
                layer_qtys,
                layer_costs,
                layer_init_costs,
                layer_rem_costs,
            ),
        )

    final_qty = (checkpoint.balance_qty if checkpoint is not None else Decimal("0")) + net_qty_delta
    final_cost = MinorMoney(replay.final_cost_minor)
    last_moment = ledger_rows[-1]["moment"]
    start_recalc_version = int(meta.get("recalc_version") or 0)
    await conn.execute(
        """
        UPDATE stock_balances
        SET
            stock_qty = %s,
            total_cost_minor = %s,
            last_moment = %s,
            recalc_from = CASE WHEN recalc_version = %s THEN NULL ELSE recalc_from END
        WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
        """,
        (
            final_qty,
            final_cost,
            last_moment,
            start_recalc_version,
            tenant_id,
            warehouse_id,
            assortment_id,
        ),
    )

    # Clear dirty flags on checkpoints that have now been replayed past.
    await conn.execute(
        """
        DELETE FROM monthly_cost_checkpoints
        WHERE tenant_id = %s
          AND warehouse_id = %s
          AND assortment_id = %s
          AND is_dirty = TRUE
        """,
        (tenant_id, warehouse_id, assortment_id),
    )

    return len(ledger_rows)
