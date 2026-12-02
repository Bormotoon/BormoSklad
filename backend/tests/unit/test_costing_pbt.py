"""Unit & Hypothesis property-based tests for pure-integer costing helpers."""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.costing.schemas import CostBalanceSnapshot
from bormosklad.modules.costing.service import calc_line_cost_minor, consume_avco


@pytest.mark.unit
@given(
    qty_int=st.integers(min_value=1, max_value=10_000),
    unit_cost=st.integers(min_value=0, max_value=1_000_000_000),
)
def test_calc_line_cost_minor_exact_integer_qty(qty_int: int, unit_cost: int) -> None:
    cost = calc_line_cost_minor(Decimal(qty_int), MinorMoney(unit_cost))
    assert cost == qty_int * unit_cost


@pytest.mark.unit
@given(
    stock_int=st.integers(min_value=1, max_value=1_000),
    total_cost=st.integers(min_value=0, max_value=1_000_000_000),
)
def test_avco_full_consumption_recovers_total_cost(stock_int: int, total_cost: int) -> None:
    bal = CostBalanceSnapshot(
        warehouse_id=uuid7(),
        assortment_id=uuid7(),
        stock_qty=Decimal(stock_int),
        total_cost_minor=MinorMoney(total_cost),
        last_moment=None,
        recalc_from=None,
    )
    cost, has_neg = consume_avco(bal, Decimal(stock_int))
    assert cost == total_cost
    assert has_neg is False
