"""Pydantic v2 DTOs for BormoStats Bridge (BormoBridge v1). Strict Zero-Float."""

from __future__ import annotations

from datetime import date, datetime  # noqa: TC003
from decimal import Decimal  # noqa: TC003
from typing import Any, Literal
from uuid import UUID  # noqa: TC003

from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.money import MinorMoney, Qty  # noqa: TC001
from bormosklad.modules.integrations.marketplaces.adapters import (  # noqa: TC001
    MarketplaceRealizationLine,
)

BridgeStatusValue = Literal["ACTIVE", "PAUSED", "DISCONNECTED"]
BridgeMarketplace = Literal["wb", "ozon", "ym"]


class BridgeSyncOptions(BaseModel):
    sync_cogs: bool = True
    sync_fbo_stocks: bool = True
    delegate_fbs_stocks: bool = True
    sync_realization: bool = True
    sync_opex_expenses: bool = True
    sync_supply_planning: bool = True
    sync_pim_catalog: bool = True


class BridgeDiscoverResponse(BaseModel):
    product: Literal["bormosklad"] = "bormosklad"
    version: str = "1.1.0"
    bridge_protocol: Literal["v1"] = "v1"
    auto_link_ready: bool = False


class BridgePairingCodeResponse(BaseModel):
    pairing_code: str
    expires_at: datetime


class BridgeConnectRequest(BaseModel):
    peer_base_url: str | None = None
    pairing_code: str | None = None
    peer_organization_id: str = "default"
    peer_api_key: str | None = None
    hmac_secret: str | None = Field(default=None, min_length=32)
    sync_options: BridgeSyncOptions = Field(default_factory=BridgeSyncOptions)


class BridgeStatusRead(BaseModel):
    connected: bool
    status: BridgeStatusValue
    peer_base_url: str | None = None
    peer_organization_id: str | None = None
    auto_discovered_peer_url: str | None = None
    sync_options: BridgeSyncOptions = Field(default_factory=BridgeSyncOptions)
    linked_skus_count: int = 0
    fbo_mirror_warehouses_count: int = 0
    last_synced_at: datetime | None = None
    last_error: str | None = None


class BridgeConnectResponse(BridgeStatusRead):
    tenant_id: UUID | None = None
    bridge_token: str | None = None
    hmac_secret: str | None = None
    local_token_jti: str | None = None


class BridgeConnectionRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    peer_product: str
    peer_base_url: str
    peer_organization_id: str
    status: BridgeStatusValue
    local_token_jti: str
    credentials_json: dict[str, Any]
    sync_options_json: dict[str, Any]
    last_synced_at: datetime | None = None
    last_error: str | None = None
    connected_at: datetime
    disconnected_at: datetime | None = None
    updated_at: datetime


class BridgeSkuLinkUpsert(BaseModel):
    assortment_id: UUID
    offer_id: str = Field(min_length=1, max_length=255)
    marketplace: Literal["wb", "ozon", "ym", "*"] = "*"
    external_product_id: str | None = None
    auto_linked: bool = True


class BridgeSkuLinkRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    assortment_id: UUID
    offer_id: str
    marketplace: str
    external_product_id: str | None = None
    auto_linked: bool
    updated_at: datetime


class BridgeSkuCogsItem(BaseModel):
    assortment_id: UUID
    offer_id: str
    marketplace: str
    accounting_unit_cost_minor: MinorMoney | None = None
    replacement_unit_cost_minor: MinorMoney | None = None
    cost_price_rub: Decimal | None = None
    replacement_cost_rub: Decimal | None = None
    erp_available_qty: Decimal
    erp_intransit_qty: Decimal
    effective_day: date


class BridgeFboStockItem(BaseModel):
    marketplace: BridgeMarketplace
    account_id: str = Field(min_length=1, max_length=128)
    offer_id: str = Field(min_length=1, max_length=255)
    external_warehouse_name: str = ""
    stock_qty: Qty = Field(ge=0)


class BridgeRealizationReportPayload(BaseModel):
    marketplace: BridgeMarketplace
    account_id: str = Field(min_length=1, max_length=128)
    period_key: str = Field(min_length=1, max_length=64)
    doc_date: date
    organization_id: UUID | None = None
    counterparty_id: UUID | None = None
    lines: list[MarketplaceRealizationLine] = Field(min_length=1)


class BridgeErpDraftRequest(BaseModel):
    draft_type: Literal["purchaseorder", "move", "productiontask"]
    warehouse_id: UUID | None = None
    target_wh_id: UUID | None = None
    counterparty_id: UUID | None = None
    lines: list[dict[str, Any]] = Field(min_length=1)


class BridgeOpexExpenseItem(BaseModel):
    external_ref: str
    category: str
    amount_rub: Decimal
    expense_date: str
    month: str
    description: str
    is_deleted: bool = False


class BridgeFbsStockDelegateRequest(BaseModel):
    marketplace: BridgeMarketplace
    account_id: str = Field(min_length=1, max_length=128)
    offer_id: str = Field(min_length=1, max_length=255)
    target_qty: int = Field(ge=0)
    warehouse_id: UUID | None = None


class BridgeSyncSummary(BaseModel):
    status: str
    linked_skus: int = 0
    cogs_items: int = 0
    opex_items: int = 0
    pushed_to_peer: bool = False
    error: str | None = None
