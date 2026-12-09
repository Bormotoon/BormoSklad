"""Pydantic v2 DTOs for inventory ledger and stock balances."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from decimal import Decimal  # noqa: TC003
from typing import Literal
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.money import MinorMoney, Qty


class LedgerEntryCreate(BaseModel):
    tenant_id: UUID
    warehouse_id: UUID
    slot_id: UUID | None = None
    assortment_id: UUID
    lot_id: UUID | None = None
    document_id: UUID
    doc_line_id: UUID
    doc_revision: int = Field(ge=1)
    doc_type: str
    moment: datetime
    direction: Literal[1, -1]
    qty_delta: Qty
    inward_unit_cost_minor: MinorMoney | None = None
    inward_total_cost_minor: MinorMoney | None = None
    computed_cost_minor: MinorMoney = MinorMoney(0)
    orig_doc_line_id: UUID | None = None
    linked_ledger_seq: int | None = None


class LedgerEntryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    seq_id: int
    tenant_id: UUID
    warehouse_id: UUID
    slot_id: UUID | None
    assortment_id: UUID
    lot_id: UUID | None
    document_id: UUID
    doc_line_id: UUID
    doc_revision: int
    doc_type: str
    moment: datetime
    direction: Literal[1, -1]
    qty_delta: Decimal
    inward_unit_cost_minor: MinorMoney | None
    computed_cost_minor: MinorMoney
    is_active: bool
    orig_doc_line_id: UUID | None = None
    linked_ledger_seq: int | None = None


class StockBalanceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: UUID
    warehouse_id: UUID
    assortment_id: UUID
    stock_qty: Decimal
    reserve_qty: Decimal
    intransit_qty: Decimal
    available_qty: Decimal
    total_cost_minor: MinorMoney
    last_moment: datetime | None
    recalc_from: datetime | None


class StockBalanceUpdate(BaseModel):
    warehouse_id: UUID
    assortment_id: UUID
    stock_qty: Decimal
    total_cost_minor: MinorMoney
    last_moment: datetime | None
    recalc_from: datetime | None
