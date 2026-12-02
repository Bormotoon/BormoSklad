"""Strict fixed-point money and quantity primitives.

INVARIANT: Never use Python `float` for money or quantities anywhere in BormoSklad.
- Money is stored as `MinorMoney` (`int` in 1/10,000 of a currency unit, i.e., 0.01 kopek/cent).
- Quantities are stored as `Decimal` (PostgreSQL `NUMERIC(18, 6)`), scaled by 10^6 at Rust FFI.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import NewType

MinorMoney = NewType("MinorMoney", int)
Qty = NewType("Qty", Decimal)

MONEY_SCALE: int = 10_000
QTY_SCALE: int = 1_000_000
QTY_QUANTIZER: Decimal = Decimal("0.000001")


def decimal_to_minor(amount: Decimal) -> MinorMoney:
    """Convert a major-unit Decimal (e.g. RUB) into 1/10,000 MinorMoney."""
    scaled = (amount * MONEY_SCALE).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return MinorMoney(int(scaled))


def minor_to_decimal(amount: MinorMoney) -> Decimal:
    """Convert MinorMoney (1/10,000 unit) to major-unit Decimal."""
    return Decimal(amount) / Decimal(MONEY_SCALE)


def qty_to_scaled_int(quantity: Decimal) -> int:
    """Convert a NUMERIC(18,6) Decimal quantity into a 10^6 scaled integer for Rust FFI."""
    quantized = quantity.quantize(QTY_QUANTIZER, rounding=ROUND_HALF_UP)
    return int(quantized * QTY_SCALE)


def scaled_int_to_qty(scaled: int) -> Qty:
    """Convert a 10^6 scaled integer from Rust FFI back into Qty (Decimal)."""
    return Qty((Decimal(scaled) / Decimal(QTY_SCALE)).quantize(QTY_QUANTIZER))
