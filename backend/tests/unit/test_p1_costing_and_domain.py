"""Unit and Hypothesis property-based tests for PHASE P1 (P1-01, P1-03, P1-04)."""

from __future__ import annotations

from decimal import Decimal

import bormosklad_core
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bormosklad.cli.migrate_moysklad import main, transform_opening_enter_payload
from bormosklad.core.money import MinorMoney, Qty, qty_to_scaled_int
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.costing.service import calc_line_cost_minor
from bormosklad.modules.docs.repository import calc_line_sum_minor
from bormosklad.modules.docs.schemas import DocumentLineCreate


@pytest.mark.unit
def test_p1_01_calc_line_sum_minor_with_discount_and_vat() -> None:
    line = DocumentLineCreate(
        assortment_id=uuid7(),
        quantity=Qty(Decimal("2")),
        price_minor=MinorMoney(100_0000),  # 100.00
        discount_bps=1000,  # 10%
        vat_rate=20,
    )
    # 2 * 100 * 0.9 = 180.00 (VAT included)
    assert calc_line_sum_minor(line, vat_enabled=True, vat_included=True) == MinorMoney(180_0000)
    # 180.00 * 1.20 = 216.00 (VAT not included)
    assert calc_line_sum_minor(line, vat_enabled=True, vat_included=False) == MinorMoney(216_0000)


@pytest.mark.unit
@given(
    receipts=st.lists(
        st.tuples(
            st.decimals(min_value=Decimal("1.000000"), max_value=Decimal("50.000000"), places=6),
            st.integers(min_value=100, max_value=500_000),
        ),
        min_size=1,
        max_size=5,
    ),
    out_fractions=st.lists(
        st.decimals(min_value=Decimal("0.100000"), max_value=Decimal("0.900000"), places=6),
        min_size=1,
        max_size=4,
    ),
)
@settings(max_examples=30)
def test_p1_03_fifo_fast_path_matches_rust_replay_exact_conservation(
    receipts: list[tuple[Decimal, int]],
    out_fractions: list[Decimal],
) -> None:
    """Verify Fast-Path fractional layer consumption has zero rounding drift vs Rust replay."""
    moves: list[bormosklad_core.LedgerMoveInput] = []
    layers: list[list[Decimal | MinorMoney]] = []
    seq = 1
    ts = 1_700_000_000_000_000

    total_stock = Decimal("0")
    total_cost = 0
    fast_line_costs: list[int] = []

    for qty, unit_cost in receipts:
        q = Qty(qty)
        uc = MinorMoney(unit_cost)
        c = calc_line_cost_minor(q, uc)
        total_stock += q
        total_cost += c
        layers.append([q, q, uc])
        fast_line_costs.append(int(c))
        moves.append(
            bormosklad_core.LedgerMoveInput(
                seq_id=seq,
                moment_micros=ts,
                direction=1,
                qty_scaled=qty_to_scaled_int(q),
                inward_unit_cost_minor=uc,
            )
        )
        seq += 1
        ts += 1_000_000

    for frac in out_fractions:
        if total_stock <= Decimal("0.001000"):
            break
        out_qty = Qty((total_stock * frac).quantize(Decimal("0.000001")))
        if out_qty <= Decimal("0"):
            continue
        to_consume = out_qty
        consumed_cost = 0
        for layer in layers:
            if to_consume <= 0:
                break
            rem = Decimal(layer[1])
            if rem <= 0:
                continue
            rem_cost = (
                int(layer[3])
                if len(layer) > 3
                else int(calc_line_cost_minor(rem, MinorMoney(int(layer[2]))))
            )
            take = min(to_consume, rem)
            new_rem = rem - take
            if take == rem:
                lc = rem_cost
            else:
                lc = (rem_cost * qty_to_scaled_int(take)) // qty_to_scaled_int(rem)
            consumed_cost += lc
            layer[1] = new_rem
            if len(layer) > 3:
                layer[3] = MinorMoney(rem_cost - lc)
            else:
                layer.append(MinorMoney(rem_cost - lc))
            to_consume -= take

        total_stock -= out_qty
        total_cost = sum(
            int(layer[3])
            if len(layer) > 3
            else int(calc_line_cost_minor(Decimal(layer[1]), MinorMoney(int(layer[2]))))
            for layer in layers
            if Decimal(layer[1]) > 0
        )
        fast_line_costs.append(consumed_cost)
        moves.append(
            bormosklad_core.LedgerMoveInput(
                seq_id=seq,
                moment_micros=ts,
                direction=-1,
                qty_scaled=qty_to_scaled_int(out_qty),
                inward_unit_cost_minor=None,
            )
        )
        seq += 1
        ts += 1_000_000

    replay = bormosklad_core.replay_fifo_batch([], moves)
    assert replay.final_cost_minor == total_cost
    assert [c for _, c, _ in replay.line_costs] == fast_line_costs


@pytest.mark.unit
def test_p1_04_migrate_cli_decimal_and_args() -> None:
    payload = transform_opening_enter_payload(
        organization_meta={"href": "org"},
        store_meta={"href": "store"},
        stock_rows=[
            {"stock": "0.000001", "price": 100, "assortment": {"meta": {"href": "a1"}}},
            {"stock": "0", "price": 100, "assortment": {"meta": {"href": "a2"}}},
        ],
        batch_index=1,
    )
    assert len(payload["positions"]) == 1
    assert main(["--bulk-size", "250"]) == 0
