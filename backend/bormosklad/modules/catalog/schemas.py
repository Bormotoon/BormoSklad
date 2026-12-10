"""Pydantic v2 DTOs for warehouses and polymorphic assortment."""

from __future__ import annotations

from datetime import date, datetime  # noqa: TC003
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, ConfigDict, Field, field_validator

from bormosklad.core.money import MinorMoney, Qty

AssortmentKind = Literal["product", "variant", "bundle", "service", "consignment"]
TrackingType = Literal["NONE", "LOT", "SERIAL", "MARKING"]
CompanyType = Literal["legal", "entrepreneur", "individual"]
ContractType = Literal["Sales", "Commission"]


class WarehouseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    code: str | None = Field(default=None, max_length=64)
    description: str | None = None
    address_storage: bool = False
    is_fbo_mirror: bool = False
    archived: bool = False


class WarehouseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    code: str | None = Field(default=None, max_length=64)
    description: str | None = None
    address_storage: bool | None = None
    is_fbo_mirror: bool | None = None
    archived: bool | None = None

    @field_validator("name", "address_storage", "is_fbo_mirror", "archived", mode="before")
    @classmethod
    def _reject_null_not_null_fields(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("Field cannot be null")
        return value


class WarehouseRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    code: str | None
    description: str | None = None
    address_storage: bool
    is_fbo_mirror: bool = False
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

    @field_validator(
        "name",
        "uom_code",
        "weight_grams",
        "volume_ml",
        "buy_price_minor",
        "sale_prices",
        "barcodes",
        "tracking_type",
        "bundle_overhead_minor",
        "attributes_json",
        "archived",
        mode="before",
    )
    @classmethod
    def _reject_null_not_null_fields(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("Field cannot be null")
        return value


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


class BundleComponentInput(BaseModel):
    component_id: UUID
    quantity: Qty = Field(gt=Decimal("0"))


class BundleComponentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: UUID
    bundle_id: UUID
    component_id: UUID
    quantity: Decimal


class ProductFolderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    parent_id: UUID | None = None
    code: str | None = Field(default=None, max_length=64)
    external_code: str | None = Field(default=None, max_length=255)
    archived: bool = False


class ProductFolderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    parent_id: UUID | None
    name: str
    code: str | None
    external_code: str | None
    archived: bool
    updated_at: datetime


class PriceTypeCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    external_code: str | None = Field(default=None, max_length=255)


class PriceTypeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    external_code: str | None


class CounterpartyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    company_type: CompanyType = "legal"
    inn: str | None = Field(default=None, max_length=16)
    kpp: str | None = Field(default=None, max_length=16)
    ogrn: str | None = Field(default=None, max_length=20)
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=64)
    legal_address: str | None = None
    actual_address: str | None = None
    code: str | None = Field(default=None, max_length=64)
    external_code: str | None = Field(default=None, max_length=255)
    sync_id: UUID | None = None
    attributes_json: dict[str, Any] = Field(default_factory=dict)
    owner_id: UUID | None = None
    department_id: UUID | None = None
    shared: bool = True
    archived: bool = False


class CounterpartyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    company_type: CompanyType | None = None
    inn: str | None = Field(default=None, max_length=16)
    kpp: str | None = Field(default=None, max_length=16)
    ogrn: str | None = Field(default=None, max_length=20)
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=64)
    legal_address: str | None = None
    actual_address: str | None = None
    code: str | None = Field(default=None, max_length=64)
    external_code: str | None = Field(default=None, max_length=255)
    attributes_json: dict[str, Any] | None = None
    archived: bool | None = None


class CounterpartyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    company_type: CompanyType
    inn: str | None
    kpp: str | None
    ogrn: str | None
    email: str | None
    phone: str | None
    legal_address: str | None
    actual_address: str | None
    code: str | None
    external_code: str | None
    sync_id: UUID | None
    attributes_json: dict[str, Any]
    owner_id: UUID | None
    department_id: UUID | None
    shared: bool
    archived: bool
    updated_at: datetime


class OrganizationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    legal_title: str | None = None
    inn: str | None = Field(default=None, max_length=16)
    kpp: str | None = Field(default=None, max_length=16)
    ogrn: str | None = Field(default=None, max_length=20)
    legal_address: str | None = None
    email: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=64)
    code: str | None = Field(default=None, max_length=64)
    external_code: str | None = Field(default=None, max_length=255)
    sync_id: UUID | None = None
    archived: bool = False


class OrganizationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    legal_title: str | None
    inn: str | None
    kpp: str | None
    ogrn: str | None
    legal_address: str | None
    email: str | None
    phone: str | None
    code: str | None
    external_code: str | None
    sync_id: UUID | None
    archived: bool
    updated_at: datetime


class ContractCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    code: str | None = Field(default=None, max_length=64)
    contract_type: ContractType = "Sales"
    organization_id: UUID
    counterparty_id: UUID
    moment: datetime | None = None
    sum_minor: MinorMoney = Field(default=MinorMoney(0), ge=0)
    sync_id: UUID | None = None
    archived: bool = False


class ContractRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    code: str | None
    contract_type: ContractType
    organization_id: UUID
    counterparty_id: UUID
    moment: datetime
    sum_minor: MinorMoney
    sync_id: UUID | None
    archived: bool
    updated_at: datetime


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    code: str | None = Field(default=None, max_length=64)
    description: str | None = None
    archived: bool = False


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    code: str | None
    description: str | None
    archived: bool
    updated_at: datetime
