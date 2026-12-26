"""Monthly cost checkpoint snapshotter and clean-checkpoint lookup."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import bormosklad_core
from psycopg.rows import dict_row

from bormosklad.core.money import MinorMoney, qty_to_scaled_int, scaled_int_to_qty
from bormosklad.modules.costing import repository

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection

    from bormosklad.modules.costing.schemas import MonthlyCheckpointRead


_EPOCH_DT = datetime(1970, 1, 1, tzinfo=UTC)


def _dt_to_micros(dt: datetime) -> int:
    delta = dt.astimezone(UTC) - _EPOCH_DT
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def month_start_utc(d: date) -> date:
    """Return the 1st of the month for `d`."""
    return date(d.year, d.month, 1)


async def find_clean_checkpoint_before(
    conn: AsyncConnection,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    recalc_from: datetime,
) -> MonthlyCheckpointRead | None:
    """Return the nearest clean checkpoint strictly before `recalc_from`."""
    return await repository.get_latest_clean_checkpoint(
        conn,
        tenant_id,
        warehouse_id,
        assortment_id,
        recalc_from,
    )


async def generate_monthly_checkpoint(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    warehouse_id: UUID,
    assortment_id: UUID,
    checkpoint_month: date,
) -> None:
    """Snapshot open FIFO layers and balance up to the end of `checkpoint_month`."""
    month_date = month_start_utc(checkpoint_month)
    if month_date.month == 12:
        next_month_start = datetime(month_date.year + 1, 1, 1, tzinfo=UTC)
    else:
        next_month_start = datetime(month_date.year, month_date.month + 1, 1, tzinfo=UTC)
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT stock_qty, total_cost_minor, recalc_from
            FROM stock_balances
            WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = %s
            FOR UPDATE
            """,
            (tenant_id, warehouse_id, assortment_id),
        )
        bal_row = await cur.fetchone()
        if bal_row is not None and bal_row["recalc_from"] is not None:
            # Never snapshot dirty/unreplayed balances as a clean checkpoint.
            return
        balance_qty = Decimal(bal_row["stock_qty"]) if bal_row else Decimal("0")
        balance_cost = MinorMoney(int(bal_row["total_cost_minor"])) if bal_row else MinorMoney(0)

        await cur.execute(
            """
            SELECT moment, seq_id
            FROM stock_ledger
            WHERE tenant_id = %s
              AND warehouse_id = %s
              AND assortment_id = %s
              AND is_active = TRUE
            ORDER BY moment DESC, seq_id DESC
            LIMIT 1
            """,
            (tenant_id, warehouse_id, assortment_id),
        )
        last_move = await cur.fetchone()
        last_outward_uc = MinorMoney(0)
        open_layers_state: list[dict[str, object]] = []
        if last_move is not None and last_move["moment"] >= next_month_start:
            # Future movements exist beyond `checkpoint_month`: replay from prior clean checkpoint
            month_start_dt = datetime(month_date.year, month_date.month, 1, tzinfo=UTC)
            prev_cp = await find_clean_checkpoint_before(
                conn, tenant_id, warehouse_id, assortment_id, month_start_dt
            )
            await cur.execute(
                """
                SELECT t.costing_method, a.tracking_type
                FROM tenants AS t
                JOIN assortment AS a ON a.tenant_id = t.id AND a.id = %s
                WHERE t.id = %s
                """,
                (assortment_id, tenant_id),
            )
            meta = await cur.fetchone()
            if meta is None:
                return
            if prev_cp is not None:
                await cur.execute(
                    """
                    SELECT
                        sl.seq_id, sl.doc_type, sl.moment, sl.direction, sl.qty_delta,
                        sl.inward_unit_cost_minor, sl.inward_total_cost_minor,
                        sl.lot_id, lot.expiry_date
                    FROM stock_ledger AS sl
                    LEFT JOIN assortment AS lot
                      ON lot.tenant_id = sl.tenant_id AND lot.id = sl.lot_id
                    WHERE sl.tenant_id = %s
                      AND sl.warehouse_id = %s
                      AND sl.assortment_id = %s
                      AND sl.is_active = TRUE
                      AND sl.moment < %s
                      AND (sl.moment, sl.seq_id) > (%s, %s)
                    ORDER BY sl.moment ASC, sl.seq_id ASC
                    """,
                    (
                        tenant_id,
                        warehouse_id,
                        assortment_id,
                        next_month_start,
                        prev_cp.cutoff_moment,
                        prev_cp.cutoff_seq_id,
                    ),
                )
            else:
                await cur.execute(
                    """
                    SELECT
                        sl.seq_id, sl.doc_type, sl.moment, sl.direction, sl.qty_delta,
                        sl.inward_unit_cost_minor, sl.inward_total_cost_minor,
                        sl.lot_id, lot.expiry_date
                    FROM stock_ledger AS sl
                    LEFT JOIN assortment AS lot
                      ON lot.tenant_id = sl.tenant_id AND lot.id = sl.lot_id
                    WHERE sl.tenant_id = %s
                      AND sl.warehouse_id = %s
                      AND sl.assortment_id = %s
                      AND sl.is_active = TRUE
                      AND sl.moment < %s
                    ORDER BY sl.moment ASC, sl.seq_id ASC
                    """,
                    (tenant_id, warehouse_id, assortment_id, next_month_start),
                )
            month_moves = await cur.fetchall()
            if not month_moves:
                if prev_cp is not None:
                    balance_qty = prev_cp.balance_qty
                    balance_cost = prev_cp.balance_cost_minor
                    cutoff_moment = prev_cp.cutoff_moment
                    cutoff_seq_id = prev_cp.cutoff_seq_id
                    last_outward_uc = prev_cp.last_outward_unit_cost_minor
                    open_layers_state = list(prev_cp.open_layers_state)
                else:
                    balance_qty = Decimal("0")
                    balance_cost = MinorMoney(0)
                    cutoff_moment = _EPOCH_DT
                    cutoff_seq_id = 0
                    open_layers_state = []
            else:
                lot_by_seq: dict[int, str | None] = {}
                init_qty_by_seq: dict[int, int] = {}
                init_layers: list[bormosklad_core.CostLayerInput] = []
                init_qty_scaled = 0
                init_cost_minor = 0
                init_deficit = 0
                init_last_uc = 0
                if prev_cp is not None:
                    init_qty_scaled = qty_to_scaled_int(prev_cp.balance_qty)
                    init_cost_minor = int(prev_cp.balance_cost_minor)
                    init_last_uc = int(prev_cp.last_outward_unit_cost_minor)
                    if init_qty_scaled < 0:
                        init_deficit = -init_qty_scaled
                    for layer in prev_cp.open_layers_state:
                        lseq = int(layer["layer_seq"])
                        lot_by_seq[lseq] = (
                            str(layer["lot_id"]) if layer.get("lot_id") is not None else None
                        )
                        init_qty_by_seq[lseq] = int(
                            layer.get("initial_qty_scaled") or layer["remaining_qty_scaled"]
                        )
                        init_layers.append(
                            bormosklad_core.CostLayerInput(
                                layer_seq=lseq,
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
                rust_moves: list[bormosklad_core.LedgerMoveInput] = []
                for r in month_moves:
                    seq_id = int(r["seq_id"])
                    lot_by_seq[seq_id] = str(r["lot_id"]) if r["lot_id"] is not None else None
                    q_scaled = qty_to_scaled_int(Decimal(r["qty_delta"]))
                    init_qty_by_seq[seq_id] = q_scaled
                    exp_date: date | None = r["expiry_date"]
                    exp_days = (exp_date - date(1970, 1, 1)).days if exp_date is not None else None
                    rust_moves.append(
                        bormosklad_core.LedgerMoveInput(
                            seq_id=seq_id,
                            moment_micros=_dt_to_micros(r["moment"]),
                            direction=int(r["direction"]),
                            qty_scaled=q_scaled,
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
                if meta["costing_method"] == "AVCO":
                    replay = bormosklad_core.replay_avco_batch(
                        init_qty_scaled, init_cost_minor, rust_moves, init_last_uc
                    )
                elif meta["tracking_type"] == "LOT":
                    replay = bormosklad_core.replay_fefo_batch(
                        init_layers, rust_moves, init_deficit, init_last_uc
                    )
                else:
                    replay = bormosklad_core.replay_fifo_batch(
                        init_layers, rust_moves, init_deficit, init_last_uc
                    )
                balance_qty = scaled_int_to_qty(replay.final_qty_scaled)
                balance_cost = MinorMoney(replay.final_cost_minor)
                last_outward_uc = MinorMoney(replay.last_outward_unit_cost_minor)
                cutoff_moment = month_moves[-1]["moment"]
                cutoff_seq_id = int(month_moves[-1]["seq_id"])
                open_layers_state = [
                    {
                        "layer_seq": layer.layer_seq,
                        "receipt_ts_micros": layer.receipt_ts_micros,
                        "initial_qty_scaled": init_qty_by_seq.get(
                            layer.layer_seq, layer.remaining_qty_scaled
                        ),
                        "remaining_qty_scaled": layer.remaining_qty_scaled,
                        "unit_cost_minor": layer.unit_cost_minor,
                        "remaining_cost_minor": layer.remaining_cost_minor,
                        "lot_id": lot_by_seq.get(layer.layer_seq),
                        "expiry_date_days": layer.expiry_date_days,
                    }
                    for layer in replay.remaining_layers
                ]
        else:
            cutoff_moment = last_move["moment"] if last_move else _EPOCH_DT
            cutoff_seq_id = int(last_move["seq_id"]) if last_move else 0

            await cur.execute(
                """
                SELECT
                    source_ledger_seq, receipt_moment, initial_qty, remaining_qty,
                    unit_cost_minor, remaining_cost_minor, lot_id, expiry_date
                FROM fifo_cost_layers
                WHERE tenant_id = %s
                  AND warehouse_id = %s
                  AND assortment_id = %s
                  AND remaining_qty > 0
                ORDER BY receipt_moment ASC, source_ledger_seq ASC
                """,
                (tenant_id, warehouse_id, assortment_id),
            )
            layer_rows = await cur.fetchall()

            open_layers_state = [
                {
                    "layer_seq": int(r["source_ledger_seq"]),
                    "receipt_ts_micros": _dt_to_micros(r["receipt_moment"]),
                    "initial_qty_scaled": qty_to_scaled_int(Decimal(r["initial_qty"])),
                    "remaining_qty_scaled": qty_to_scaled_int(Decimal(r["remaining_qty"])),
                    "unit_cost_minor": int(r["unit_cost_minor"]),
                    "remaining_cost_minor": int(r["remaining_cost_minor"]),
                    "lot_id": str(r["lot_id"]) if r["lot_id"] is not None else None,
                    "expiry_date_days": (
                        (r["expiry_date"] - date(1970, 1, 1)).days
                        if r["expiry_date"] is not None
                        else None
                    ),
                }
                for r in layer_rows
            ]

    await repository.upsert_monthly_checkpoint(
        conn,
        tenant_id=tenant_id,
        warehouse_id=warehouse_id,
        assortment_id=assortment_id,
        checkpoint_month=month_date,
        balance_qty=balance_qty,
        balance_cost_minor=balance_cost,
        open_layers_state=open_layers_state,
        cutoff_moment=cutoff_moment,
        cutoff_seq_id=cutoff_seq_id,
        is_dirty=False,
        last_outward_unit_cost_minor=last_outward_uc,
    )
