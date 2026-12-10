"""Pydantic v2 DTOs for documents, positions, links, and states."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, ConfigDict, Field, field_validator

from bormosklad.core.money import MinorMoney, Qty

DocType = Literal[
    "customerorder",
    "purchaseorder",
    "supply",
    "enter",
    "salesreturn",
    "demand",
    "loss",
    "purchasereturn",
    "move",
    "retaildemand",
    "retailsalesreturn",
    "processing",
    "inventory",
    "invoiceout",
    "invoicein",
    "factureout",
    "facturein",
    "commissionreportin",
    "commissionreportout",
    "internalorder",
    "pricelist",
]
OverheadDist = Literal["price", "weight", "volume"]
ReserveMode = Literal["NONE", "ALL", "LINE"]


class DocumentLineCreate(BaseModel):
    assortment_id: UUID
    lot_id: UUID | None = None
    slot_id: UUID | None = None
    target_slot_id: UUID | None = None
    quantity: Qty = Field(gt=Decimal("0"))
    reserve_qty: Qty = Field(default=Qty(Decimal("0")), ge=Decimal("0"))
    intransit_qty: Qty = Field(default=Qty(Decimal("0")), ge=Decimal("0"))
    price_minor: MinorMoney = Field(default=MinorMoney(0), ge=0)
    discount_bps: int = Field(default=0, ge=0, le=10_000)
    vat_rate: int = Field(default=0, ge=0, le=100)
    tracking_codes: list[str] = Field(default_factory=list)


class DocumentLineRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    document_id: UUID
    line_no: int
    assortment_id: UUID
    lot_id: UUID | None
    slot_id: UUID | None
    target_slot_id: UUID | None = None
    quantity: Decimal
    reserve_qty: Decimal
    intransit_qty: Decimal
    price_minor: MinorMoney
    discount_bps: int
    vat_rate: int
    allocated_overhead_minor: MinorMoney
    computed_cost_minor: MinorMoney
    has_negative_cost: bool
    tracking_codes: list[str]


class DocumentCreate(BaseModel):
    doc_type: DocType
    doc_number: str = Field(min_length=1, max_length=64)
    moment: datetime | None = None
    applicable: bool = False
    state_id: UUID | None = None
    organization_id: UUID
    counterparty_id: UUID | None = None
    contract_id: UUID | None = None
    project_id: UUID | None = None
    warehouse_id: UUID | None = None
    target_wh_id: UUID | None = None
    currency_code: str = Field(default="RUB", min_length=3, max_length=3)
    currency_rate: Decimal = Field(default=Decimal("1.0"), gt=Decimal("0"))
    vat_enabled: bool = False
    vat_included: bool = True
    overhead_minor: MinorMoney = Field(default=MinorMoney(0), ge=0)
    overhead_dist: OverheadDist = "price"
    reserve_mode: ReserveMode = "NONE"
    sync_id: UUID | None = None
    external_code: str | None = None
    attributes_json: dict[str, Any] = Field(default_factory=dict)
    owner_id: UUID | None = None
    department_id: UUID | None = None
    shared: bool = True
    positions: list[DocumentLineCreate] = Field(default_factory=list)
    linked_parent_doc_ids: list[UUID] = Field(default_factory=list)


class DocumentUpdate(BaseModel):
    doc_number: str | None = Field(default=None, min_length=1, max_length=64)
    moment: datetime | None = None
    applicable: bool | None = None
    state_id: UUID | None = None
    counterparty_id: UUID | None = None
    contract_id: UUID | None = None
    project_id: UUID | None = None
    warehouse_id: UUID | None = None
    target_wh_id: UUID | None = None
    vat_enabled: bool | None = None
    vat_included: bool | None = None
    overhead_minor: MinorMoney | None = Field(default=None, ge=0)
    overhead_dist: OverheadDist | None = None
    reserve_mode: ReserveMode | None = None
    external_code: str | None = None
    attributes_json: dict[str, Any] | None = None
    positions: list[DocumentLineCreate] | None = None

    @field_validator(
        "doc_number",
        "moment",
        "applicable",
        "vat_enabled",
        "vat_included",
        "overhead_minor",
        "overhead_dist",
        "reserve_mode",
        "attributes_json",
        "positions",
        mode="before",
    )
    @classmethod
    def _reject_null_not_null_fields(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    doc_type: DocType
    doc_number: str
    moment: datetime
    applicable: bool
    state_id: UUID | None
    organization_id: UUID
    counterparty_id: UUID | None
    contract_id: UUID | None
    project_id: UUID | None
    warehouse_id: UUID | None
    target_wh_id: UUID | None
    currency_code: str
    currency_rate: Decimal
    vat_enabled: bool
    vat_included: bool
    sum_minor: MinorMoney
    overhead_minor: MinorMoney
    overhead_dist: OverheadDist
    reserve_mode: ReserveMode
    sync_id: UUID | None
    external_code: str | None
    attributes_json: dict[str, Any]
    owner_id: UUID | None
    department_id: UUID | None
    shared: bool
    revision: int
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    positions: list[DocumentLineRead] = Field(default_factory=list)


class DocumentLinkRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: UUID
    parent_doc_id: UUID
    child_doc_id: UUID
    link_type: str


class DocumentStateCreate(BaseModel):
    doc_type: DocType
    name: str = Field(min_length=1, max_length=128)
    color: int = Field(default=0, ge=0)
    state_type: Literal["Regular", "Successful", "Unsuccessful"] = "Regular"


class DocumentStateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    doc_type: DocType
    name: str
    color: int
    state_type: Literal["Regular", "Successful", "Unsuccessful"]
