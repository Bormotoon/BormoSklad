from __future__ import annotations

from decimal import Decimal

import bormosklad_core
import pytest
from hypothesis import given
from hypothesis import strategies as st

from bormosklad.core.money import (
    MinorMoney,
    decimal_to_minor,
    minor_to_decimal,
    qty_to_scaled_int,
    scaled_int_to_qty,
)


@pytest.mark.unit
def test_money_and_qty_conversions() -> None:
    amount = Decimal("1234.5678")
    minor = decimal_to_minor(amount)
    assert minor == MinorMoney(12_345_678)
    assert minor_to_decimal(minor) == amount

    qty = Decimal("3.125000")
    scaled = qty_to_scaled_int(qty)
    assert scaled == 3_125_000
    assert scaled_int_to_qty(scaled) == qty


@pytest.mark.unit
def test_rust_fifo_batch_and_negative_stock() -> None:
    moves = [
        bormosklad_core.LedgerMoveInput(
            seq_id=1,
            moment_micros=1_000_000,
            direction=1,
            qty_scaled=10_000_000,  # 10.0
            inward_unit_cost_minor=100_0000,  # 100.0000
        ),
        bormosklad_core.LedgerMoveInput(
            seq_id=2,
            moment_micros=2_000_000,
            direction=-1,
            qty_scaled=15_000_000,  # 15.0 (5.0 uncovered -> negative cost flag)
        ),
    ]
    res = bormosklad_core.replay_fifo_batch([], moves)
    assert res.line_costs == [(1, 1000_0000, False), (2, 1000_0000, True)]
    assert res.final_qty_scaled == 0
    assert res.final_cost_minor == 0
    assert res.remaining_layers == []


@pytest.mark.unit
@given(
    total=st.integers(min_value=-1_000_000, max_value=1_000_000),
    weights=st.lists(st.integers(min_value=1, max_value=100_000), min_size=1, max_size=30),
)
def test_rust_overhead_allocation_property(total: int, weights: list[int]) -> None:
    allocated = bormosklad_core.allocate_overhead_largest_remainder(total, weights)
    assert len(allocated) == len(weights)
    assert sum(allocated) == total


@pytest.mark.unit
def test_rust_remap_filter_parser() -> None:
    clauses = bormosklad_core.parse_remap_filter(
        "moment>=2026-01-01 00:00:00;code~=SKU;applicable=true"
    )
    assert [(c.field, c.operator, c.value) for c in clauses] == [
        ("moment", ">=", "2026-01-01 00:00:00"),
        ("code", "~=", "SKU"),
        ("applicable", "=", "true"),
    ]

    with pytest.raises(bormosklad_core.RemapFilterSyntaxError):
        bormosklad_core.parse_remap_filter("invalid_clause_without_op")


@pytest.mark.unit
def test_rust_zpl_datamatrix_label() -> None:
    zpl = bormosklad_core.build_zpl_datamatrix_label("Товар А", "010460000000000121abc")
    assert "^BXN,4,200,0,0,1,_" in zpl
    assert "^FH_^FD_1010460000000000121abc^FS" in zpl
