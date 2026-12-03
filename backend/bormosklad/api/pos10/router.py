"""POS API 1.0 router (/api/posap/1.0/) for retail shifts, sales, returns, and Fiscal API 1.0."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from bormosklad.api.v2.deps import AuthDep, DbPoolDep, require_scope
from bormosklad.core.config import get_settings
from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.rbac import check_employee_abac
from bormosklad.modules.retail.marking import (
    GisMtClient,
    HttpGisMtClient,
    LocalModuleClient,
    validate_datamatrix_permissive,
)
from bormosklad.modules.retail.service import (
    FiscalReceiptRead,
    RetailShiftRead,
    RetailStoreCreate,
    RetailStoreRead,
    close_retail_shift,
    create_retail_store,
    open_retail_shift,
    record_fiscal_receipt,
    record_fiscal_receipt_in_tx,
    require_open_shift,
)
from bormosklad.services.posting import create_document_in_tx


def get_marking_clients() -> tuple[GisMtClient | None, LocalModuleClient | None]:
    """Build configured GIS MT and Local Module clients (overrideable via FastAPI DI)."""
    settings = get_settings()
    online: GisMtClient | None = None
    if settings.gis_mt_token or settings.gis_mt_api_key:
        online = HttpGisMtClient(
            base_url=settings.gis_mt_base_url,
            token=settings.gis_mt_token,
            api_key=settings.gis_mt_api_key,
        )
    local: LocalModuleClient | None = None
    if settings.local_module_url:
        local = LocalModuleClient(
            base_url=settings.local_module_url,
            username=settings.local_module_username,
            password=settings.local_module_password,
        )
    return online, local


pos10_router = APIRouter(prefix="/api/posap/1.0", tags=["pos1.0"])


class OpenShiftRequest(BaseModel):
    retail_store_id: UUID
    opening_cash_minor: MinorMoney = Field(default=MinorMoney(0), ge=0)
    sync_id: UUID | None = None


class CloseShiftRequest(BaseModel):
    closing_cash_minor: MinorMoney = Field(ge=0)


class PosSaleLine(BaseModel):
    assortment_id: UUID
    quantity: Decimal = Field(gt=Decimal("0"))
    price_minor: MinorMoney = Field(ge=0)
    datamatrix: str | None = None


class PosSaleRequest(BaseModel):
    retail_shift_id: UUID
    organization_id: UUID
    warehouse_id: UUID
    doc_number: str
    sync_id: UUID | None = None
    lines: list[PosSaleLine]


class PosCashOpRequest(BaseModel):
    retail_shift_id: UUID
    amount_minor: MinorMoney = Field(ge=0)


@pos10_router.post(
    "/entity/retailstore",
    response_model=RetailStoreRead,
    dependencies=[Depends(require_scope("retail:write"))],
)
async def pos_create_store(
    payload: RetailStoreCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> RetailStoreRead:
    return await create_retail_store(pool, auth.tenant_id, payload)


@pos10_router.post(
    "/entity/retailshift",
    response_model=RetailShiftRead,
    dependencies=[Depends(require_scope("retail:write"))],
)
async def pos_open_shift(
    payload: OpenShiftRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> RetailShiftRead:
    return await open_retail_shift(
        pool,
        auth.tenant_id,
        retail_store_id=payload.retail_store_id,
        cashier_id=auth.actor_id,
        opening_cash_minor=payload.opening_cash_minor,
        sync_id=payload.sync_id,
    )


@pos10_router.put(
    "/entity/retailshift/{shift_id}/close",
    response_model=RetailShiftRead,
    dependencies=[Depends(require_scope("retail:write"))],
)
async def pos_close_shift(
    shift_id: UUID,
    payload: CloseShiftRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> RetailShiftRead:
    shift = await close_retail_shift(
        pool, auth.tenant_id, shift_id, closing_cash_minor=payload.closing_cash_minor
    )
    if shift is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shift not found")
    return shift


@pos10_router.post(
    "/entity/retaildemand",
    dependencies=[Depends(require_scope("retail:write"))],
)
async def pos_retail_demand(
    payload: PosSaleRequest,
    pool: DbPoolDep,
    auth: AuthDep,
    marking_clients: tuple[GisMtClient | None, LocalModuleClient | None] = Depends(
        get_marking_clients
    ),
) -> dict[str, Any]:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=payload.warehouse_id,
            )
    await require_open_shift(pool, auth.tenant_id, payload.retail_shift_id)
    online_client, local_client = marking_clients
    marking_results: list[dict[str, Any]] = []
    doc_lines: list[DocumentLineCreate] = []
    for ln in payload.lines:
        if ln.datamatrix:
            res = await validate_datamatrix_permissive(
                ln.datamatrix,
                online_client=online_client,
                local_client=local_client,
            )
            if not res.valid:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Marking code validation failed: {ln.datamatrix}",
                )
            marking_results.append(res.model_dump(mode="json"))
        doc_lines.append(
            DocumentLineCreate(
                assortment_id=ln.assortment_id,
                quantity=Qty(ln.quantity),
                price_minor=ln.price_minor,
                tracking_codes=[ln.datamatrix] if ln.datamatrix else [],
            )
        )

    async with tenant_tx(pool, auth.tenant_id) as conn:
        doc = await create_document_in_tx(
            conn,
            auth.tenant_id,
            DocumentCreate(
                doc_type="retaildemand",
                doc_number=payload.doc_number,
                applicable=True,
                organization_id=payload.organization_id,
                warehouse_id=payload.warehouse_id,
                sync_id=payload.sync_id,
                positions=doc_lines,
            ),
        )
        receipt = await record_fiscal_receipt_in_tx(
            conn,
            auth.tenant_id,
            retail_shift_id=payload.retail_shift_id,
            document_id=doc.id,
            receipt_type="SELL",
            total_minor=doc.sum_minor,
            marking_check_result={"checks": marking_results},
        )
    return {
        "document": doc.model_dump(mode="json"),
        "fiscal_receipt": receipt.model_dump(mode="json"),
    }


@pos10_router.post(
    "/entity/retailsalesreturn",
    dependencies=[Depends(require_scope("retail:write"))],
)
async def pos_retail_return(
    payload: PosSaleRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> dict[str, Any]:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=payload.warehouse_id,
            )
    await require_open_shift(pool, auth.tenant_id, payload.retail_shift_id)
    doc_lines = [
        DocumentLineCreate(
            assortment_id=ln.assortment_id,
            quantity=Qty(ln.quantity),
            price_minor=ln.price_minor,
            tracking_codes=[ln.datamatrix] if ln.datamatrix else [],
        )
        for ln in payload.lines
    ]
    async with tenant_tx(pool, auth.tenant_id) as conn:
        doc = await create_document_in_tx(
            conn,
            auth.tenant_id,
            DocumentCreate(
                doc_type="retailsalesreturn",
                doc_number=payload.doc_number,
                applicable=True,
                organization_id=payload.organization_id,
                warehouse_id=payload.warehouse_id,
                sync_id=payload.sync_id,
                positions=doc_lines,
            ),
        )
        receipt = await record_fiscal_receipt_in_tx(
            conn,
            auth.tenant_id,
            retail_shift_id=payload.retail_shift_id,
            document_id=doc.id,
            receipt_type="RETURN",
            total_minor=doc.sum_minor,
        )
    return {
        "document": doc.model_dump(mode="json"),
        "fiscal_receipt": receipt.model_dump(mode="json"),
    }


@pos10_router.post(
    "/entity/retaildrawercashin",
    response_model=FiscalReceiptRead,
    dependencies=[Depends(require_scope("retail:write"))],
)
async def pos_cash_in(
    payload: PosCashOpRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> FiscalReceiptRead:
    await require_open_shift(pool, auth.tenant_id, payload.retail_shift_id)
    return await record_fiscal_receipt(
        pool,
        auth.tenant_id,
        retail_shift_id=payload.retail_shift_id,
        document_id=None,
        receipt_type="CASH_IN",
        total_minor=payload.amount_minor,
    )


@pos10_router.post(
    "/entity/retaildrawercashout",
    response_model=FiscalReceiptRead,
    dependencies=[Depends(require_scope("retail:write"))],
)
async def pos_cash_out(
    payload: PosCashOpRequest,
    pool: DbPoolDep,
    auth: AuthDep,
) -> FiscalReceiptRead:
    await require_open_shift(pool, auth.tenant_id, payload.retail_shift_id)
    return await record_fiscal_receipt(
        pool,
        auth.tenant_id,
        retail_shift_id=payload.retail_shift_id,
        document_id=None,
        receipt_type="CASH_OUT",
        total_minor=payload.amount_minor,
    )
