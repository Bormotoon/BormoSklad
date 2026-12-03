"""Pydantic v2 DTOs for management reports (Stock, Turnover, Profitability, Settlements)."""

from __future__ import annotations

from decimal import Decimal  # noqa: TC003
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel

from bormosklad.core.money import MinorMoney  # noqa: TC001


class StockReportRow(BaseModel):
    warehouse_id: UUID
    assortment_id: UUID
    assortment_name: str
    stock_qty: Decimal
    reserve_qty: Decimal
    intransit_qty: Decimal
    available_qty: Decimal
    total_cost_minor: MinorMoney | None = None
    avg_age_days: int = 0


class TurnoverReportRow(BaseModel):
    assortment_id: UUID
    assortment_name: str
    inward_qty: Decimal
    inward_cost_minor: MinorMoney | None = None
    outward_qty: Decimal
    outward_cost_minor: MinorMoney | None = None


class ProfitReportRow(BaseModel):
    group_id: UUID | None
    group_name: str
    revenue_minor: MinorMoney
    cogs_minor: MinorMoney | None = None
    profit_minor: MinorMoney | None = None
    margin_bps: int | None = None


class CounterpartySettlementRow(BaseModel):
    counterparty_id: UUID
    counterparty_name: str
    demands_minor: MinorMoney
    supplies_minor: MinorMoney
    payments_in_minor: MinorMoney
    payments_out_minor: MinorMoney
    balance_minor: MinorMoney
