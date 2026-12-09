"""/api/v2/integrations router: marketplaces, webhooks/DLQ, CommerceML, thermal labels."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field

from bormosklad.api.v2.deps import AuthDep, DbPoolDep, require_scope
from bormosklad.core.db import tenant_tx
from bormosklad.modules.integrations.commerceml.exchange import (
    export_commerceml_catalog,
    parse_commerceml_catalog,
)
from bormosklad.modules.integrations.marketplaces.state_table import (
    MarketplaceProvider,
    SyncChannelRead,
    create_marketplace_channel,
    register_sku_sync_mapping,
)
from bormosklad.modules.integrations.webhooks import (
    WebhookCreate,
    WebhookRead,
    create_webhook,
    list_webhooks,
    replay_dlq_entry,
)
from bormosklad.modules.printing.print_agent import generate_thermal_label

router = APIRouter(prefix="/integrations", tags=["integrations"])


class ChannelCreateRequest(BaseModel):
    provider: MarketplaceProvider
    name: str = Field(min_length=1, max_length=255)
    warehouse_id: UUID
    safety_buffer: int = Field(default=0, ge=0)
    external_warehouse_id: str | None = None
    credentials_json: dict[str, Any] = Field(default_factory=dict)


class SkuMappingRequest(BaseModel):
    channel_id: UUID
    warehouse_id: UUID
    assortment_id: UUID
    external_sku: str = Field(min_length=1, max_length=255)
    external_warehouse_id: str | None = None


class ThermalLabelRequest(BaseModel):
    lang: Literal["zpl", "tspl"] = "zpl"
    title: str = Field(min_length=1, max_length=255)
    barcode_data: str = ""
    price_text: str = ""
    barcode_type: Literal["datamatrix", "gs1_128", "ean13", "price_tag"] = "datamatrix"
    dpi: int = 203
    width_mm: int = 58
    height_mm: int = 40


class CommerceMLImportRequest(BaseModel):
    import_xml: str
    offers_xml: str | None = None


@router.post(
    "/marketplaces/channels",
    response_model=SyncChannelRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("integrations:write"))],
)
async def api_create_marketplace_channel(
    payload: ChannelCreateRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> SyncChannelRead:
    return await create_marketplace_channel(
        pool,
        auth.tenant_id,
        provider=payload.provider,
        name=payload.name,
        warehouse_id=payload.warehouse_id,
        safety_buffer=payload.safety_buffer,
        external_warehouse_id=payload.external_warehouse_id,
        credentials_json=payload.credentials_json,
    )


@router.post(
    "/marketplaces/mappings",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("integrations:write"))],
)
async def api_register_marketplace_mapping(
    payload: SkuMappingRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> None:
    await register_sku_sync_mapping(
        pool,
        auth.tenant_id,
        channel_id=payload.channel_id,
        warehouse_id=payload.warehouse_id,
        assortment_id=payload.assortment_id,
        external_sku=payload.external_sku,
        external_warehouse_id=payload.external_warehouse_id,
    )


@router.post(
    "/webhooks",
    response_model=WebhookRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("integrations:write"))],
)
async def api_create_webhook(
    payload: WebhookCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> WebhookRead:
    return await create_webhook(pool, auth.tenant_id, payload)


@router.get(
    "/webhooks",
    response_model=list[WebhookRead],
    dependencies=[Depends(require_scope("integrations:read"))],
)
async def api_list_webhooks(pool: DbPoolDep, auth: AuthDep) -> list[WebhookRead]:
    return await list_webhooks(pool, auth.tenant_id)


@router.post(
    "/webhooks/dlq/{dlq_id}/replay",
    dependencies=[Depends(require_scope("integrations:write"))],
)
async def api_replay_webhook_dlq(
    dlq_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> dict[str, str]:
    delivery_id = await replay_dlq_entry(pool, auth.tenant_id, dlq_id)
    if delivery_id is None:
        from fastapi import HTTPException, status

        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="DLQ entry not found")
    return {"delivery_id": str(delivery_id)}


@router.get(
    "/commerceml/export",
    dependencies=[Depends(require_scope("integrations:read"))],
)
async def api_export_commerceml(pool: DbPoolDep, auth: AuthDep) -> dict[str, str]:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        from bormosklad.modules.catalog import repository as catalog_repo

        items = await catalog_repo.list_assortment(conn, auth.tenant_id, limit=1000)
    imp_xml, off_xml = export_commerceml_catalog([it.model_dump() for it in items])
    return {"import_xml": imp_xml, "offers_xml": off_xml}


@router.post(
    "/commerceml/import",
    dependencies=[Depends(require_scope("integrations:write"))],
)
async def api_import_commerceml(
    payload: CommerceMLImportRequest,
    _auth: AuthDep,
) -> dict[str, Any]:
    products = parse_commerceml_catalog(payload.import_xml, payload.offers_xml)
    return {"parsed_count": len(products), "items": [p.model_dump(mode="json") for p in products]}


@router.post(
    "/printing/labels",
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_generate_thermal_label(
    payload: ThermalLabelRequest,
    _auth: AuthDep,
) -> Response:
    cmd = generate_thermal_label(
        lang=payload.lang,
        title=payload.title,
        barcode_data=payload.barcode_data,
        price_text=payload.price_text,
        barcode_type=payload.barcode_type,
        dpi=payload.dpi,
        width_mm=payload.width_mm,
        height_mm=payload.height_mm,
    )
    return Response(content=cmd, media_type="text/plain; charset=utf-8")
