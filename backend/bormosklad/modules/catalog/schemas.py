"""Pydantic v2 DTOs for warehouses and polymorphic assortment."""

from __future__ import annotations

from datetime import date, datetime  # noqa: TC003
from typing import Any, Literal
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.money import MinorMoney

AssortmentKind = Literal["product", "variant", "bundle", "service", "consignment"]
TrackingType = Literal["NONE", "LOT", "SERIAL", "MARKING"]


class WarehouseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    code: str | None = Field(default=None, max_length=64)
    address_storage: bool = False
    archived: bool = False


class WarehouseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    code: str | None = Field(default=None, max_length=64)
    address_storage: bool | None = None
    archived: bool | None = None


class WarehouseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    code: str | None
    address_storage: bool
    archived: bool


class AssortmentCreate(BaseModel):
    kind: AssortmentKind = "product"
    parent_id: UUID | None = None
    folder_id: UUID | None = None
    name: str = Field(min_length=1, max_length=255)
    code: str | None = Field(default=None, max_length=64)
    article: str | None = Field(default=None, max_length=128)
    external_code: str | None = Field(default=None, max_length=255)
    sync_id: UUID | None = None
    uom_code: str = Field(default="796", max_length=16)
    weight_grams: int = Field(default=0, ge=0)
    volume_ml: int = Field(default=0, ge=0)
    buy_price_minor: MinorMoney = Field(default=MinorMoney(0), ge=0)
    sale_prices: list[dict[str, Any]] = Field(default_factory=list)
    barcodes: list[dict[str, str]] = Field(default_factory=list)
    tracking_type: TrackingType = "NONE"
    lot_label: str | None = Field(default=None, max_length=128)
    expiry_date: date | None = None
    bundle_overhead_minor: MinorMoney = Field(default=MinorMoney(0), ge=0)
    attributes_json: dict[str, Any] = Field(default_factory=dict)
    owner_id: UUID | None = None
    department_id: UUID | None = None
    shared: bool = True
    archived: bool = False


class AssortmentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    code: str | None = Field(default=None, max_length=64)
    article: str | None = Field(default=None, max_length=128)
    external_code: str | None = Field(default=None, max_length=255)
    folder_id: UUID | None = None
    uom_code: str | None = Field(default=None, max_length=16)
    weight_grams: int | None = Field(default=None, ge=0)
    volume_ml: int | None = Field(default=None, ge=0)
    buy_price_minor: MinorMoney | None = Field(default=None, ge=0)
    sale_prices: list[dict[str, Any]] | None = None
    barcodes: list[dict[str, str]] | None = None
    tracking_type: TrackingType | None = None
    lot_label: str | None = Field(default=None, max_length=128)
    expiry_date: date | None = None
    bundle_overhead_minor: MinorMoney | None = Field(default=None, ge=0)
    attributes_json: dict[str, Any] | None = None
    archived: bool | None = None


class AssortmentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    kind: AssortmentKind
    parent_id: UUID | None
    folder_id: UUID | None
    name: str
    code: str | None
    article: str | None
    external_code: str | None
    sync_id: UUID | None
    uom_code: str
    weight_grams: int
    volume_ml: int
    buy_price_minor: MinorMoney
    sale_prices: list[dict[str, Any]]
    barcodes: list[dict[str, str]]
    tracking_type: TrackingType
    lot_label: str | None
    expiry_date: date | None
    bundle_overhead_minor: MinorMoney
    attributes_json: dict[str, Any]
    owner_id: UUID | None
    department_id: UUID | None
    shared: bool
    archived: bool
    updated_at: datetime
