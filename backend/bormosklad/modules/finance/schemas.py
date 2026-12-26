"""Pydantic v2 DTOs for finance, settlements, Cashflow, and P&L."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from typing import Literal
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.money import MinorMoney  # noqa: TC001

PaymentDocType = Literal["paymentin", "paymentout", "cashin", "cashout"]


class PaymentArticleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    kind: Literal["INCOME", "EXPENSE", "BOTH"] = "BOTH"
    include_in_mp_pnl: bool = True


class PaymentArticleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    kind: str
    include_in_mp_pnl: bool = True
    archived: bool


class PaymentCreate(BaseModel):
    doc_type: PaymentDocType
    doc_number: str = Field(min_length=1, max_length=64)
    moment: datetime | None = None
    applicable: bool = True
    organization_id: UUID
    counterparty_id: UUID | None = None
    contract_id: UUID | None = None
    article_id: UUID | None = None
    linked_doc_id: UUID | None = None
    amount_minor: MinorMoney = Field(ge=0)
    purpose: str | None = None
    sync_id: UUID | None = None


class PaymentUpdate(BaseModel):
    doc_number: str | None = Field(default=None, min_length=1, max_length=64)
    moment: datetime | None = None
    applicable: bool | None = None
    counterparty_id: UUID | None = None
    contract_id: UUID | None = None
    article_id: UUID | None = None
    linked_doc_id: UUID | None = None
    amount_minor: MinorMoney | None = Field(default=None, ge=0)
    purpose: str | None = None


class PaymentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    doc_type: PaymentDocType
    doc_number: str
    moment: datetime
    applicable: bool
    organization_id: UUID
    counterparty_id: UUID | None
    contract_id: UUID | None
    article_id: UUID | None
    linked_doc_id: UUID | None
    amount_minor: MinorMoney
    direction: Literal[1, -1]
    purpose: str | None
    sync_id: UUID | None
    is_active: bool
    created_at: datetime


class CounterpartyBalanceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: UUID
    counterparty_id: UUID
    balance_minor: MinorMoney
    updated_at: datetime


class CashflowReport(BaseModel):
    inflow_minor: MinorMoney
    outflow_minor: MinorMoney
    net_cashflow_minor: MinorMoney


class PnlReport(BaseModel):
    revenue_minor: MinorMoney
    cogs_minor: MinorMoney
    gross_profit_minor: MinorMoney
    expenses_minor: MinorMoney
    net_profit_minor: MinorMoney
    gross_margin_bps: int
