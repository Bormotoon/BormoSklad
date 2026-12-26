"""Pydantic v2 DTOs for costing Fast-Path, checkpoints, and backdated replay."""

from __future__ import annotations

from datetime import date, datetime  # noqa: TC003
from decimal import Decimal  # noqa: TC003
from typing import Any, Literal
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.money import MinorMoney, Qty

CostingMethod = Literal["FIFO", "AVCO"]
StockPolicy = Literal["STRICT_BLOCK", "PERMISSIVE"]
TrackingType = Literal["NONE", "LOT", "SERIAL", "MARKING"]


class CostLayerRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    warehouse_id: UUID
    assortment_id: UUID
    lot_id: UUID | None
    expiry_date: date | None
    source_ledger_seq: int
    receipt_moment: datetime
    initial_qty: Decimal
    remaining_qty: Decimal
    unit_cost_minor: MinorMoney
    initial_cost_minor: MinorMoney = MinorMoney(0)
    remaining_cost_minor: MinorMoney = MinorMoney(0)


class CostBalanceSnapshot(BaseModel):
    warehouse_id: UUID
    assortment_id: UUID
    stock_qty: Decimal
    total_cost_minor: MinorMoney
    last_moment: datetime | None
    recalc_from: datetime | None


class PostingMoveInput(BaseModel):
    warehouse_id: UUID
    assortment_id: UUID
    lot_id: UUID | None = None
    expiry_date: date | None = None
    slot_id: UUID | None = None
    doc_line_id: UUID
    direction: Literal[1, -1]
    qty: Qty
    inward_unit_cost_minor: MinorMoney | None = None
    inward_total_cost_minor: MinorMoney | None = None
    tracking_type: TrackingType = "NONE"
    is_sales_return: bool = False


class PostingLineCostResult(BaseModel):
    doc_line_id: UUID
    computed_cost_minor: MinorMoney
    has_negative_cost: bool
    is_backdated: bool


class MonthlyCheckpointRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: UUID
    warehouse_id: UUID
    assortment_id: UUID
    checkpoint_month: date
    balance_qty: Decimal
    balance_cost_minor: MinorMoney
    open_layers_state: list[dict[str, Any]]
    is_dirty: bool
    cutoff_moment: datetime
    cutoff_seq_id: int
    last_outward_unit_cost_minor: MinorMoney = MinorMoney(0)


class CostingPostingOutput(BaseModel):
    line_results: list[PostingLineCostResult]
    updated_balances: list[CostBalanceSnapshot]
    repost_enqueued_keys: list[tuple[UUID, UUID]] = Field(default_factory=list)
