"""/api/v2/integrations router: marketplaces, webhooks/DLQ, CommerceML, thermal labels."""

from __future__ import annotations

import base64
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from bormosklad.api.v2.deps import AuthDep, DbPoolDep, require_scope
from bormosklad.core.config import get_settings
from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.service import list_assortment
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.docs.service import list_documents
from bormosklad.modules.integrations.commerceml.exchange import (
    CommerceMLOrder,
    export_commerceml_catalog,
    export_commerceml_orders,
    parse_commerceml_catalog,
    parse_commerceml_orders,
)
from bormosklad.modules.integrations.edo.upd503 import (
    Upd503ImportResult,
    import_upd_503_to_supply_in_tx,
)
from bormosklad.modules.integrations.marketplaces.adapters import MarketplaceRealizationLine
from bormosklad.modules.integrations.marketplaces.fbs_and_reports import (
    FbsShipmentCreate,
    FbsShipmentRead,
    RealizationImportResult,
    bind_fbs_sgtin,
    create_fbs_shipment,
    generate_fbs_shipment_zpl,
    import_marketplace_realization_report,
    list_fbs_shipments,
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
from bormosklad.modules.printing.gotenberg import GotenbergOfficeAdapter
from bormosklad.modules.printing.print_agent import generate_thermal_label
from bormosklad.services.posting import create_document_in_tx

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
    import_xml: str | None = None
    offers_xml: str | None = None
    import_xml_b64: str | None = None
    offers_xml_b64: str | None = None
    warehouse_id: UUID | None = None
    organization_id: UUID | None = None


class CommerceMLOrdersImportRequest(BaseModel):
    orders_xml: str | None = None
    orders_xml_b64: str | None = None
    organization_id: UUID | None = None
    warehouse_id: UUID | None = None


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
    items = await list_assortment(pool, auth.tenant_id, limit=1000)
    imp_xml, off_xml = export_commerceml_catalog([it.model_dump() for it in items])
    return {"import_xml": imp_xml, "offers_xml": off_xml}


@router.post(
    "/commerceml/import",
    dependencies=[Depends(require_scope("integrations:write"))],
)
async def api_import_commerceml(
    payload: CommerceMLImportRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> dict[str, Any]:
    imp_raw: str | bytes | None = (
        base64.b64decode(payload.import_xml_b64)
        if payload.import_xml_b64 is not None
        else payload.import_xml
    )
    if imp_raw is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="import_xml or import_xml_b64 is required",
        )
    off_raw: str | bytes | None = (
        base64.b64decode(payload.offers_xml_b64)
        if payload.offers_xml_b64 is not None
        else payload.offers_xml
    )
    products = parse_commerceml_catalog(imp_raw, off_raw)
    created = 0
    updated = 0
    enter_lines: list[DocumentLineCreate] = []
    async with tenant_tx(pool, auth.tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        for prod in products:
            ext_id = prod.external_id.strip() or prod.name
            s_id = uuid5(NAMESPACE_URL, f"cml:{auth.tenant_id}:{ext_id}")
            barcodes_json = [{"value": bc} for bc in prod.barcodes]
            sale_prices_json = [{"priceType": "retail", "value": int(prod.price_minor) // 100}]
            await cur.execute(
                """
                SELECT id FROM assortment
                WHERE tenant_id = %s AND (external_code = %s OR sync_id = %s)
                LIMIT 1
                """,
                (auth.tenant_id, ext_id, s_id),
            )
            existing = await cur.fetchone()
            if existing is not None:
                item_id = existing["id"]
                await cur.execute(
                    """
                    UPDATE assortment
                    SET name = %s,
                        article = COALESCE(%s, article),
                        sale_prices = %s::jsonb,
                        barcodes = CASE
                            WHEN %s::jsonb = '[]'::jsonb THEN barcodes
                            ELSE %s::jsonb
                        END,
                        updated_at = NOW()
                    WHERE tenant_id = %s AND id = %s
                    """,
                    (
                        prod.name,
                        prod.article,
                        Jsonb(sale_prices_json),
                        Jsonb(barcodes_json),
                        Jsonb(barcodes_json),
                        auth.tenant_id,
                        item_id,
                    ),
                )
                updated += 1
            else:
                item_id = uuid7()
                await cur.execute(
                    """
                    INSERT INTO assortment (
                        id, tenant_id, kind, name, article, external_code, sync_id,
                        sale_prices, barcodes
                    ) VALUES (%s, %s, 'product', %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        item_id,
                        auth.tenant_id,
                        prod.name,
                        prod.article,
                        ext_id,
                        s_id,
                        Jsonb(sale_prices_json),
                        Jsonb(barcodes_json),
                    ),
                )
                created += 1
            if prod.quantity > Decimal("0"):
                enter_lines.append(
                    DocumentLineCreate(
                        assortment_id=item_id,
                        quantity=Qty(prod.quantity),
                        price_minor=prod.price_minor,
                    )
                )

        enter_doc_id: UUID | None = None
        if enter_lines and payload.warehouse_id is not None and payload.organization_id is not None:
            enter_doc = await create_document_in_tx(
                conn,
                auth.tenant_id,
                DocumentCreate(
                    doc_type="enter",
                    doc_number=f"CML-{uuid7().hex[:8]}",
                    applicable=True,
                    organization_id=payload.organization_id,
                    warehouse_id=payload.warehouse_id,
                    positions=enter_lines,
                ),
            )
            enter_doc_id = enter_doc.id

    return {
        "parsed_count": len(products),
        "created": created,
        "updated": updated,
        "enter_document_id": str(enter_doc_id) if enter_doc_id else None,
        "items": [p.model_dump(mode="json") for p in products],
    }


@router.get(
    "/commerceml/orders/export",
    dependencies=[Depends(require_scope("integrations:read"))],
)
async def api_export_commerceml_orders(pool: DbPoolDep, auth: AuthDep) -> dict[str, str]:
    docs = await list_documents(pool, auth.tenant_id, doc_type="customerorder", limit=500)
    orders = [
        CommerceMLOrder(
            external_id=str(d.id),
            doc_number=d.doc_number,
            sum_minor=d.sum_minor,
        )
        for d in docs
    ]
    return {"orders_xml": export_commerceml_orders(orders)}


@router.post(
    "/commerceml/orders/import",
    dependencies=[Depends(require_scope("integrations:write"))],
)
async def api_import_commerceml_orders(
    payload: CommerceMLOrdersImportRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> dict[str, Any]:
    raw: str | bytes | None = (
        base64.b64decode(payload.orders_xml_b64)
        if payload.orders_xml_b64 is not None
        else payload.orders_xml
    )
    if raw is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="orders_xml or orders_xml_b64 is required",
        )
    orders = parse_commerceml_orders(raw)
    created_ids: list[str] = []
    if orders and payload.organization_id is not None and payload.warehouse_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            for o in orders:
                s_id = uuid5(NAMESPACE_URL, f"cml-order:{auth.tenant_id}:{o.external_id}")
                doc = await create_document_in_tx(
                    conn,
                    auth.tenant_id,
                    DocumentCreate(
                        doc_type="customerorder",
                        doc_number=o.doc_number or f"CML-{uuid7().hex[:6]}",
                        applicable=False,
                        organization_id=payload.organization_id,
                        warehouse_id=payload.warehouse_id,
                        sync_id=s_id,
                        positions=[],
                    ),
                )
                created_ids.append(str(doc.id))
    return {
        "parsed_count": len(orders),
        "created_ids": created_ids,
        "orders": [o.model_dump(mode="json") for o in orders],
    }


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


class CustomOfficePrintRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_b64: str = Field(min_length=1)


@router.post(
    "/printing/custom",
    dependencies=[Depends(require_scope("docs:read"))],
)
async def api_print_custom_office(
    payload: CustomOfficePrintRequest,
    _auth: AuthDep,
) -> Response:
    settings = get_settings()
    if not settings.gotenberg_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Gotenberg office printing is not configured (GOTENBERG_URL)",
        )
    try:
        raw = base64.b64decode(payload.content_b64, validate=True)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base64 payload",
        ) from exc
    async with GotenbergOfficeAdapter(settings.gotenberg_url) as adapter:
        pdf_bytes = await adapter.convert_office_to_pdf(payload.filename, raw)
    return Response(content=pdf_bytes, media_type="application/pdf")


class Upd503ImportRequest(BaseModel):
    xml_content: str = Field(min_length=1)
    organization_id: UUID | None = None
    warehouse_id: UUID | None = None


@router.post(
    "/edo/upd503/import",
    response_model=Upd503ImportResult,
    dependencies=[Depends(require_scope("docs:write"))],
)
async def api_import_upd503(
    pool: DbPoolDep,
    auth: AuthDep,
    payload: Upd503ImportRequest,
) -> Upd503ImportResult:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        return await import_upd_503_to_supply_in_tx(
            conn,
            auth.tenant_id,
            payload.xml_content.encode("utf-8"),
            organization_id=payload.organization_id,
            warehouse_id=payload.warehouse_id,
        )


class RealizationImportRequest(BaseModel):
    doc_number: str = Field(min_length=1, max_length=64)
    organization_id: UUID
    counterparty_id: UUID | None = None
    lines: list[MarketplaceRealizationLine] = Field(min_length=1)


@router.post(
    "/marketplaces/channels/{channel_id}/realization-import",
    response_model=RealizationImportResult,
    dependencies=[Depends(require_scope("docs:write"))],
)
async def api_import_marketplace_realization(
    channel_id: UUID,
    payload: RealizationImportRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> RealizationImportResult:
    async def _create_comm_doc(
        conn: Any,
        t_id: UUID,
        doc_dict: dict[str, Any],
    ) -> UUID:
        lines = [
            DocumentLineCreate(
                assortment_id=p["assortment_id"],
                quantity=Qty(p["quantity"]),
                price_minor=MinorMoney(int(p["price_minor"])),
            )
            for p in doc_dict["positions"]
        ]
        doc = await create_document_in_tx(
            conn,
            t_id,
            DocumentCreate(
                doc_type="commissionreportin",
                doc_number=str(doc_dict["doc_number"]),
                applicable=bool(doc_dict["applicable"]),
                organization_id=doc_dict["organization_id"],
                counterparty_id=doc_dict.get("counterparty_id"),
                warehouse_id=doc_dict["warehouse_id"],
                overhead_minor=MinorMoney(int(doc_dict["overhead_minor"])),
                attributes_json=dict(doc_dict["attributes_json"]),
                positions=lines,
            ),
        )
        return doc.id

    try:
        return await import_marketplace_realization_report(
            pool,
            auth.tenant_id,
            channel_id=channel_id,
            doc_number=payload.doc_number,
            lines=payload.lines,
            organization_id=payload.organization_id,
            counterparty_id=payload.counterparty_id,
            create_commission_doc_cb=_create_comm_doc,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/marketplaces/fbs/shipments",
    response_model=FbsShipmentRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("integrations:write"))],
)
async def api_create_fbs_shipment(
    payload: FbsShipmentCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> FbsShipmentRead:
    return await create_fbs_shipment(pool, auth.tenant_id, payload)


@router.get(
    "/marketplaces/fbs/shipments",
    response_model=list[FbsShipmentRead],
    dependencies=[Depends(require_scope("integrations:read"))],
)
async def api_list_fbs_shipments(
    pool: DbPoolDep,
    auth: AuthDep,
    channel_id: Annotated[UUID | None, Query()] = None,
) -> list[FbsShipmentRead]:
    return await list_fbs_shipments(pool, auth.tenant_id, channel_id=channel_id)


class FbsSgtinRequest(BaseModel):
    order_doc_id: UUID
    sgtin_codes: list[str] = Field(min_length=1)


@router.post(
    "/marketplaces/fbs/shipments/{shipment_id}/sgtin",
    response_model=FbsShipmentRead,
    dependencies=[Depends(require_scope("integrations:write"))],
)
async def api_bind_fbs_sgtin(
    shipment_id: UUID,
    payload: FbsSgtinRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> FbsShipmentRead:
    updated = await bind_fbs_sgtin(
        pool,
        auth.tenant_id,
        shipment_id,
        order_doc_id=payload.order_doc_id,
        sgtin_codes=payload.sgtin_codes,
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="FBS shipment not found")
    return updated


@router.get(
    "/marketplaces/fbs/shipments/{shipment_id}/stickers",
    dependencies=[Depends(require_scope("integrations:read"))],
)
async def api_get_fbs_stickers(
    shipment_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> Response:
    updated = await generate_fbs_shipment_zpl(pool, auth.tenant_id, shipment_id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="FBS shipment not found")
    return Response(
        content=(updated.sticker_zpl or "").encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="fbs-{shipment_id}.zpl"'},
    )
