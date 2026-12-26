"""/api/v2/catalog router with cursor pagination."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

import httpx
import sqlalchemy as sa
from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from bormosklad.api.v2.deps import (
    AuthDep,
    DbPoolDep,
    mask_v2_payload,
    require_scope,
    strip_v2_cost_fields,
)
from bormosklad.core.db import fetch_all_sa, tenant_tx
from bormosklad.core.money import MinorMoney
from bormosklad.modules.catalog.attributes import (
    AttributeDefinitionCreate,
    AttributeDefinitionRead,
    CustomEntityCreate,
    CustomEntityRead,
    create_attribute_definition,
    create_custom_entity,
)
from bormosklad.modules.catalog.currencies_discounts import (
    BonusTransactionCreate,
    BonusTransactionRead,
    CurrencyCreate,
    CurrencyRead,
    CurrencyUpdate,
    DiscountCreate,
    DiscountRead,
    create_bonus_transaction,
    create_currency,
    create_discount,
    get_counterparty_bonus_balance,
    list_bonus_transactions,
    list_currencies,
    list_discounts,
    sync_cbr_rates,
    update_currency,
)
from bormosklad.modules.catalog.files_service import (
    EntityFileCreate,
    EntityFileMeta,
    delete_entity_file,
    list_entity_files,
    save_entity_file,
)
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    AssortmentRead,
    AssortmentUpdate,
    BundleComponentInput,
    BundleComponentRead,
    ContractCreate,
    ContractRead,
    CounterpartyCreate,
    CounterpartyRead,
    OrganizationCreate,
    OrganizationRead,
    PriceTypeCreate,
    PriceTypeRead,
    ProductFolderCreate,
    ProductFolderRead,
    ProjectCreate,
    ProjectRead,
    WarehouseCreate,
    WarehouseRead,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_contract,
    create_counterparty,
    create_organization,
    create_price_type,
    create_product_folder,
    create_project,
    create_warehouse,
    find_assortment_by_barcode,
    get_assortment,
    get_bundle_components,
    list_counterparties,
    list_organizations,
    list_price_types,
    list_product_folders,
    list_warehouses,
    set_bundle_components,
    update_assortment,
)
from bormosklad.modules.catalog.tables import assortment_table


class CursorPage[T](BaseModel):
    items: list[T]
    next_cursor: UUID | None = None


router = APIRouter(prefix="/catalog", tags=["catalog"])


@router.post(
    "/warehouses",
    response_model=WarehouseRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_warehouse(
    payload: WarehouseCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> WarehouseRead:
    return await create_warehouse(pool, auth.tenant_id, payload)


@router.get(
    "/warehouses",
    response_model=list[WarehouseRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_warehouses(pool: DbPoolDep, auth: AuthDep) -> list[WarehouseRead]:
    return await list_warehouses(pool, auth.tenant_id)


@router.post(
    "/assortment",
    response_model=AssortmentRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_assortment(
    payload: AssortmentCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> AssortmentRead | JSONResponse:
    if not auth.can_view_cost and payload.buy_price_minor != 0:
        from bormosklad.core.errors import PermissionDeniedError

        raise PermissionDeniedError("Cannot set buy_price_minor without can_view_cost")
    item = await create_assortment(pool, auth.tenant_id, payload)
    return mask_v2_payload(
        item, can_view_cost=auth.can_view_cost, status_code=status.HTTP_201_CREATED
    )


@router.get(
    "/assortment",
    response_model=CursorPage[AssortmentRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_assortment(
    pool: DbPoolDep,
    auth: AuthDep,
    after_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> CursorPage[AssortmentRead] | JSONResponse:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        stmt = sa.select(assortment_table).where(
            assortment_table.c.tenant_id == auth.tenant_id,
            assortment_table.c.archived.is_(False),
        )
        if after_id is not None:
            stmt = stmt.where(assortment_table.c.id > after_id)
        stmt = stmt.order_by(assortment_table.c.id.asc()).limit(limit + 1)
        rows = await fetch_all_sa(conn, stmt)

    items = [AssortmentRead.model_validate(r) for r in rows[:limit]]
    next_cursor = items[-1].id if len(rows) > limit and items else None
    page = CursorPage(items=items, next_cursor=next_cursor)
    return mask_v2_payload(page, can_view_cost=auth.can_view_cost)


@router.get(
    "/assortment/{assortment_id}",
    response_model=AssortmentRead,
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_get_assortment(
    assortment_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> AssortmentRead | JSONResponse:
    item = await get_assortment(pool, auth.tenant_id, assortment_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assortment not found")
    return mask_v2_payload(item, can_view_cost=auth.can_view_cost)


@router.put(
    "/assortment/{assortment_id}",
    response_model=AssortmentRead,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_update_assortment(
    assortment_id: UUID,
    payload: AssortmentUpdate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> AssortmentRead | JSONResponse:
    if not auth.can_view_cost and "buy_price_minor" in payload.model_fields_set:
        from bormosklad.core.errors import PermissionDeniedError

        raise PermissionDeniedError("Cannot modify buy_price_minor without can_view_cost")
    item = await update_assortment(pool, auth.tenant_id, assortment_id, payload)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assortment not found")
    return mask_v2_payload(item, can_view_cost=auth.can_view_cost)


@router.post(
    "/counterparties",
    response_model=CounterpartyRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_counterparty(
    payload: CounterpartyCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> CounterpartyRead:
    return await create_counterparty(pool, auth.tenant_id, payload)


@router.get(
    "/counterparties",
    response_model=list[CounterpartyRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_counterparties(
    pool: DbPoolDep,
    auth: AuthDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[CounterpartyRead]:
    return await list_counterparties(pool, auth.tenant_id, limit=limit, offset=offset)


@router.post(
    "/organizations",
    response_model=OrganizationRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_organization(
    payload: OrganizationCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> OrganizationRead:
    return await create_organization(pool, auth.tenant_id, payload)


@router.get(
    "/organizations",
    response_model=list[OrganizationRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_organizations(pool: DbPoolDep, auth: AuthDep) -> list[OrganizationRead]:
    return await list_organizations(pool, auth.tenant_id)


@router.post(
    "/folders",
    response_model=ProductFolderRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_folder(
    payload: ProductFolderCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> ProductFolderRead:
    return await create_product_folder(pool, auth.tenant_id, payload)


@router.get(
    "/folders",
    response_model=list[ProductFolderRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_folders(pool: DbPoolDep, auth: AuthDep) -> list[ProductFolderRead]:
    return await list_product_folders(pool, auth.tenant_id)


@router.post(
    "/price-types",
    response_model=PriceTypeRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_price_type(
    payload: PriceTypeCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> PriceTypeRead:
    return await create_price_type(pool, auth.tenant_id, payload)


@router.get(
    "/price-types",
    response_model=list[PriceTypeRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_price_types(pool: DbPoolDep, auth: AuthDep) -> list[PriceTypeRead]:
    return await list_price_types(pool, auth.tenant_id)


@router.post(
    "/contracts",
    response_model=ContractRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_contract(
    payload: ContractCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> ContractRead:
    return await create_contract(pool, auth.tenant_id, payload)


@router.post(
    "/projects",
    response_model=ProjectRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_project(
    payload: ProjectCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> ProjectRead:
    return await create_project(pool, auth.tenant_id, payload)


@router.put(
    "/bundles/{bundle_id}/components",
    response_model=list[BundleComponentRead],
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_set_bundle_components(
    bundle_id: UUID,
    components: list[BundleComponentInput],
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[BundleComponentRead]:
    return await set_bundle_components(pool, auth.tenant_id, bundle_id, components)


@router.get(
    "/bundles/{bundle_id}/components",
    response_model=list[BundleComponentRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_get_bundle_components(
    bundle_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[BundleComponentRead]:
    return await get_bundle_components(pool, auth.tenant_id, bundle_id)


@router.get(
    "/assortment/by-barcode/{barcode}",
    response_model=list[AssortmentRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_find_assortment_by_barcode(
    barcode: str,
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[AssortmentRead] | JSONResponse:
    items = await find_assortment_by_barcode(pool, auth.tenant_id, barcode)
    if not items:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Assortment not found")
    if auth.can_view_cost:
        return items
    return JSONResponse(
        content=strip_v2_cost_fields([i.model_dump(mode="json") for i in items]),
    )


@router.post(
    "/attributes",
    response_model=AttributeDefinitionRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_attribute(
    payload: AttributeDefinitionCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> AttributeDefinitionRead:
    return await create_attribute_definition(pool, auth.tenant_id, payload)


@router.post(
    "/custom-entities",
    response_model=CustomEntityRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_custom_entity(
    payload: CustomEntityCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> CustomEntityRead:
    return await create_custom_entity(pool, auth.tenant_id, payload)


class SyncCbrRequest(BaseModel):
    xml_content: str | None = None


@router.get(
    "/currencies",
    response_model=list[CurrencyRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_currencies(
    pool: DbPoolDep,
    auth: AuthDep,
    include_archived: Annotated[bool, Query()] = False,
) -> list[CurrencyRead]:
    return await list_currencies(pool, auth.tenant_id, include_archived=include_archived)


@router.post(
    "/currencies",
    response_model=CurrencyRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_currency(
    payload: CurrencyCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> CurrencyRead:
    return await create_currency(pool, auth.tenant_id, payload)


@router.patch(
    "/currencies/{currency_id}",
    response_model=CurrencyRead,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_update_currency(
    currency_id: UUID,
    payload: CurrencyUpdate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> CurrencyRead:
    updated = await update_currency(pool, auth.tenant_id, currency_id, payload)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Currency not found")
    return updated


@router.post(
    "/currencies/sync-cbr",
    response_model=list[CurrencyRead],
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_sync_cbr_rates(
    pool: DbPoolDep,
    auth: AuthDep,
    payload: Annotated[SyncCbrRequest | None, Body()] = None,
) -> list[CurrencyRead]:
    if payload is not None and payload.xml_content:
        xml_bytes = payload.xml_content.encode("utf-8")
    else:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            resp = await client.get("https://www.cbr.ru/scripts/XML_daily.asp")
            resp.raise_for_status()
            xml_bytes = resp.content
    return await sync_cbr_rates(pool, auth.tenant_id, xml_bytes)


@router.get(
    "/discounts",
    response_model=list[DiscountRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_discounts(
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[DiscountRead]:
    return await list_discounts(pool, auth.tenant_id)


@router.post(
    "/discounts",
    response_model=DiscountRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_discount(
    payload: DiscountCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> DiscountRead:
    return await create_discount(pool, auth.tenant_id, payload)


@router.get(
    "/bonuses",
    response_model=list[BonusTransactionRead],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_bonuses(
    pool: DbPoolDep,
    auth: AuthDep,
    counterparty_id: Annotated[UUID | None, Query()] = None,
) -> list[BonusTransactionRead]:
    return await list_bonus_transactions(pool, auth.tenant_id, counterparty_id=counterparty_id)


@router.post(
    "/bonuses",
    response_model=BonusTransactionRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_create_bonus(
    payload: BonusTransactionCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> BonusTransactionRead:
    return await create_bonus_transaction(pool, auth.tenant_id, payload)


@router.get(
    "/bonuses/balance/{counterparty_id}",
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_get_bonus_balance(
    counterparty_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> dict[str, str | int]:
    balance: MinorMoney = await get_counterparty_bonus_balance(
        pool, auth.tenant_id, counterparty_id
    )
    return {"counterparty_id": str(counterparty_id), "balance_minor": int(balance)}


@router.get(
    "/assortment/{assortment_id}/images",
    response_model=list[EntityFileMeta],
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_list_assortment_images(
    assortment_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[EntityFileMeta]:
    return await list_entity_files(
        pool, auth.tenant_id, entity_type="assortment", entity_id=assortment_id, kind="image"
    )


@router.post(
    "/assortment/{assortment_id}/images",
    response_model=EntityFileMeta,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_upload_assortment_image(
    assortment_id: UUID,
    payload: EntityFileCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> EntityFileMeta:
    try:
        return await save_entity_file(
            pool,
            auth.tenant_id,
            entity_type="assortment",
            entity_id=assortment_id,
            payload=payload.model_copy(update={"kind": "image"}),
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.delete(
    "/assortment/{assortment_id}/images/{file_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("catalog:write"))],
)
async def api_delete_assortment_image(
    assortment_id: UUID,
    file_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> None:
    deleted = await delete_entity_file(
        pool,
        auth.tenant_id,
        entity_type="assortment",
        entity_id=assortment_id,
        file_id=file_id,
    )
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")


@router.get(
    "/files/{file_id}/download",
    dependencies=[Depends(require_scope("catalog:read"))],
)
async def api_download_entity_file(
    file_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> StreamingResponse:
    import io
    import re

    from bormosklad.modules.catalog.files_service import get_entity_file_bytes

    res = await get_entity_file_bytes(pool, auth.tenant_id, file_id)
    if res is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    meta, raw = res
    if meta.entity_type not in (
        "product",
        "variant",
        "bundle",
        "service",
        "consignment",
        "assortment",
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", meta.filename).strip("_") or "file"
    return StreamingResponse(
        io.BytesIO(raw),
        media_type=meta.content_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}"',
            "ETag": f'"{meta.sha256_hex}"',
            "Content-Length": str(len(raw)),
        },
    )
