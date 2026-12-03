"""Batch Rust replay service for backdated `costing.repost_sku`."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

import bormosklad_core
from psycopg.rows import dict_row

from bormosklad.core.money import QTY_SCALE, MinorMoney, qty_to_scaled_int, scaled_int_to_qty
from bormosklad.core.outbox import enqueue_task
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.costing.checkpoints import find_clean_checkpoint_before
from bormosklad.modules.costing.repository import mark_checkpoints_dirty_from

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
) -> int:
    """Replay active `stock_ledger` movements via `bormosklad_core` and batch-update PG18.

    Caller MUST hold `tenant_tx` and `FOR UPDATE` on `(warehouse_id, assortment_id)`
    in `stock_balances`. Returns number of replayed ledger rows.
    """
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT t.costing_method, a.tracking_type, sb.recalc_from
            FROM tenants AS t
            JOIN assortment AS a ON a.tenant_id = t.id AND a.id = %s
            JOIN stock_balances AS sb
              ON sb.tenant_id = t.id
             AND sb.warehouse_id = %s
             AND sb.assortment_id = a.id
            WHERE t.id = %s
            """,
            (assortment_id, warehouse_id, tenant_id),
        )
        meta = await cur.fetchone()
        if meta is None:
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
                    source_ledger_seq, receipt_moment, initial_qty, remaining_qty, unit_cost_minor
                )
                SELECT
                    v.id, %s, %s, %s, v.lot_id, v.expiry_date,
                    v.seq_id, v.moment, v.init_qty, v.rem_qty, v.unit_cost
                FROM unnest(
                    %s::uuid[], %s::uuid[], %s::date[], %s::bigint[], %s::timestamptz[],
                    %s::numeric(18,6)[], %s::numeric(18,6)[], %s::bigint[]
                ) AS v(id, lot_id, expiry_date, seq_id, moment, init_qty, rem_qty, unit_cost)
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
            )
        )

    # Single batch call into Rust (GIL released).
    init_deficit = (
        max(0, -qty_to_scaled_int(checkpoint.balance_qty)) if checkpoint is not None else 0
    )
    if costing_method == "AVCO":
        init_qty = qty_to_scaled_int(checkpoint.balance_qty) if checkpoint is not None else 0
        init_cost = int(checkpoint.balance_cost_minor) if checkpoint is not None else 0
        replay = bormosklad_core.replay_avco_batch(init_qty, init_cost, moves)
    elif tracking_type == "LOT":
        replay = bormosklad_core.replay_fefo_batch(initial_layers, moves, init_deficit)
    else:
        replay = bormosklad_core.replay_fifo_batch(initial_layers, moves, init_deficit)

    seq_ids = [seq for seq, _, _ in replay.line_costs]
    costs = [cost for _, cost, _ in replay.line_costs]
    neg_flags = [neg for _, _, neg in replay.line_costs]
    doc_line_ids = [line_ids_by_seq[seq] for seq in seq_ids]

    # Batch-update stock_ledger and document_lines via UNNEST.
    await conn.execute(
        """
        UPDATE stock_ledger AS sl
        SET computed_cost_minor = v.cost_minor
        FROM unnest(%s::bigint[], %s::bigint[]) AS v(seq_id, cost_minor)
        WHERE sl.tenant_id = %s AND sl.seq_id = v.seq_id
        """,
        (seq_ids, costs, tenant_id),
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
        neg_by_orig: dict[UUID, bool] = {}
        for r, (_, _, neg) in zip(ledger_rows, replay.line_costs, strict=True):
            oid = r["orig_doc_line_id"] or r["doc_line_id"]
            neg_by_orig[oid] = neg_by_orig.get(oid, False) or neg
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
                has_negative_cost = v.has_neg
            FROM unnest(%s::uuid[], %s::boolean[]) AS v(orig_id, has_neg)
            WHERE dl.tenant_id = %s
              AND dl.id = v.orig_id
              AND EXISTS (
                  SELECT 1 FROM stock_ledger AS sl
                  WHERE sl.tenant_id = dl.tenant_id
                    AND sl.is_active = TRUE
                    AND sl.orig_doc_line_id = dl.id
              )
            """,
            (list(neg_by_orig.keys()), list(neg_by_orig.values()), tenant_id),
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
                """,
                (
                    [s for s, _ in changed_move_seqs],
                    [c for _, c in changed_move_seqs],
                    tenant_id,
                ),
            )
            paired_rows = await cur.fetchall()
        cascade_targets: dict[tuple[UUID, UUID], datetime] = {}
        for pr in paired_rows:
            qty_scaled = qty_to_scaled_int(Decimal(pr["qty_delta"]))
            new_unit = (
                ((int(pr["new_out_cost"]) + int(pr["ovh"])) * QTY_SCALE) // qty_scaled
                if qty_scaled > 0
                else 0
            )
            await conn.execute(
                """
                UPDATE stock_ledger
                SET inward_unit_cost_minor = %s
                WHERE tenant_id = %s AND seq_id = %s
                """,
                (new_unit, tenant_id, pr["in_seq_id"]),
            )
            key = (pr["target_wh_id"], pr["assortment_id"])
            mom: datetime = pr["moment"]
            if key not in cascade_targets or mom < cascade_targets[key]:
                cascade_targets[key] = mom
        for (t_wh, t_sku), mom in cascade_targets.items():
            await conn.execute(
                """
                UPDATE stock_balances
                SET recalc_from = COALESCE(LEAST(recalc_from, %s), %s)
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
                """,
                (mom, mom, tenant_id, t_wh, t_sku),
            )
            await mark_checkpoints_dirty_from(conn, tenant_id, t_wh, t_sku, mom)
            lock_key = f"repost:{tenant_id}:{t_wh}:{t_sku}"
            await enqueue_task(
                conn,
                queue_name="costing",
                task_name="costing.repost_sku",
                args={
                    "tenant_id": str(tenant_id),
                    "warehouse_id": str(t_wh),
                    "assortment_id": str(t_sku),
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
                source_ledger_seq, receipt_moment, initial_qty, remaining_qty, unit_cost_minor
            )
            SELECT
                v.id, %s, %s, %s, v.lot_id, v.expiry_date,
                v.seq_id, v.moment, v.init_qty, v.rem_qty, v.unit_cost
            FROM unnest(
                %s::uuid[], %s::uuid[], %s::date[], %s::bigint[], %s::timestamptz[],
                %s::numeric(18,6)[], %s::numeric(18,6)[], %s::bigint[]
            ) AS v(id, lot_id, expiry_date, seq_id, moment, init_qty, rem_qty, unit_cost)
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
            ),
        )

    final_qty = (checkpoint.balance_qty if checkpoint is not None else Decimal("0")) + net_qty_delta
    final_cost = MinorMoney(replay.final_cost_minor)
    last_moment = ledger_rows[-1]["moment"]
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
        (final_qty, final_cost, last_moment, tenant_id, warehouse_id, assortment_id),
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
