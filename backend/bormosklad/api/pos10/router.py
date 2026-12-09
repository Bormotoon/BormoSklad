"""POS API 1.0 router (/api/posap/1.0/) for retail shifts, sales, returns, and Fiscal API 1.0."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from bormosklad.api.v2.deps import AuthDep, DbPoolDep, require_scope, strip_v2_cost_fields
from bormosklad.core.config import get_settings
from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.rbac import check_employee_abac
from bormosklad.modules.retail.fiscal_adapter import (
    FiscalAdapter,
    FiscalReceiptRequest,
    HttpFiscalApi10Adapter,
    StubFiscalAdapter,
)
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
    list_retail_shifts,
    list_retail_stores,
    open_retail_shift,
    record_fiscal_receipt,
    record_fiscal_receipt_in_tx,
    require_open_shift,
    require_open_shift_context,
)
from bormosklad.services.posting import create_document_in_tx


def get_marking_clients(
    request: Request,
) -> tuple[GisMtClient | None, LocalModuleClient | None]:
    """Build or reuse configured GIS MT and Local Module clients (overrideable via FastAPI DI)."""
    settings = get_settings()
    online: GisMtClient | None = getattr(request.app.state, "gis_mt_client", None)
    if online is None and (settings.gis_mt_token or settings.gis_mt_api_key):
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


def get_fiscal_adapter() -> FiscalAdapter:
    """Resolve Fiscal API 1.0 adapter (forbid StubFiscalAdapter in production)."""
    settings = get_settings()
    if settings.fiscal_api_url:
        return HttpFiscalApi10Adapter(
            base_url=settings.fiscal_api_url,
            account_id=settings.fiscal_account_id,
            signing_secret=settings.fiscal_rsa_private_key_pem or settings.secret_key,
        )
    if settings.env in ("development", "test"):
        return StubFiscalAdapter(env=settings.env)
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Fiscal API adapter is not configured in production",
    )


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


async def _check_pos_shift_abac(
    pool: DbPoolDep,
    auth: AuthDep,
    shift_id: UUID,
) -> None:
    if auth.actor_id is None:
        return
    async with tenant_tx(pool, auth.tenant_id) as conn:
        cur = await conn.execute(
            """
            SELECT rs.warehouse_id
            FROM retail_shifts AS sh
            JOIN retail_stores AS rs ON rs.tenant_id = sh.tenant_id AND rs.id = sh.retail_store_id
            WHERE sh.tenant_id = %s AND sh.id = %s
            """,
            (auth.tenant_id, shift_id),
        )
        row = await cur.fetchone()
        if row is not None:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=row[0],
            )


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
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=payload.warehouse_id,
            )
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
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            cur = await conn.execute(
                "SELECT warehouse_id FROM retail_stores WHERE tenant_id = %s AND id = %s",
                (auth.tenant_id, payload.retail_store_id),
            )
            row = await cur.fetchone()
            if row is not None:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=row[0],
                )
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
    await _check_pos_shift_abac(pool, auth, shift_id)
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
    marking_clients: Annotated[
        tuple[GisMtClient | None, LocalModuleClient | None],
        Depends(get_marking_clients),
    ],
    fiscal_adapter: Annotated[FiscalAdapter, Depends(get_fiscal_adapter)],
) -> dict[str, Any]:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=payload.warehouse_id,
            )
    shift_ctx = await require_open_shift_context(pool, auth.tenant_id, payload.retail_shift_id)
    if (
        payload.warehouse_id != shift_ctx.warehouse_id
        or payload.organization_id != shift_ctx.organization_id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="POS sale warehouse/organization does not match retail store of shift",
        )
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
        if payload.sync_id is not None:
            from bormosklad.modules.docs import service as docs_service

            existing_doc = await docs_service.get_document_by_sync_id(
                conn, auth.tenant_id, "retaildemand", payload.sync_id
            )
            if existing_doc is not None:
                cur_rec = await conn.execute(
                    "SELECT * FROM fiscal_receipts "
                    "WHERE tenant_id = %s AND document_id = %s LIMIT 1",
                    (auth.tenant_id, existing_doc.id),
                )
                rec_row = await cur_rec.fetchone()
                doc_dict = existing_doc.model_dump(mode="json")
                if not auth.can_view_cost:
                    doc_dict = strip_v2_cost_fields(doc_dict)
                return {
                    "document": doc_dict,
                    "fiscal_receipt": (
                        FiscalReceiptRead.model_validate(
                            dict(zip([d[0] for d in cur_rec.description], rec_row, strict=True))
                        ).model_dump(mode="json")
                        if rec_row is not None and cur_rec.description is not None
                        else None
                    ),
                }
        if not shift_ctx.allow_negative_stock and doc_lines:
            req_qty_by_sku: dict[UUID, Decimal] = {}
            for dl in doc_lines:
                req_qty_by_sku[dl.assortment_id] = (
                    req_qty_by_sku.get(dl.assortment_id, Decimal("0")) + dl.quantity
                )
            sorted_skus = sorted(req_qty_by_sku.keys())
            cur = await conn.execute(
                """
                SELECT assortment_id, available_qty
                FROM stock_balances
                WHERE tenant_id = %s AND warehouse_id = %s AND assortment_id = ANY(%s)
                ORDER BY assortment_id ASC
                FOR UPDATE
                """,
                (auth.tenant_id, payload.warehouse_id, sorted_skus),
            )
            avail_map = {r[0]: Decimal(r[1]) for r in await cur.fetchall()}
            for sku_id, needed in req_qty_by_sku.items():
                if avail_map.get(sku_id, Decimal("0")) < needed:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Insufficient stock for assortment {sku_id} in retail store",
                    )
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
        fisc_res = await fiscal_adapter.fiscalize(
            FiscalReceiptRequest(
                tenant_id=auth.tenant_id,
                retail_shift_id=payload.retail_shift_id,
                document_id=doc.id,
                receipt_type="SELL",
                total_minor=doc.sum_minor,
                marking_checks=marking_results,
            )
        )
        receipt = await record_fiscal_receipt_in_tx(
            conn,
            auth.tenant_id,
            retail_shift_id=payload.retail_shift_id,
            document_id=doc.id,
            receipt_type="SELL",
            total_minor=doc.sum_minor,
            fn_number=fisc_res.fn_number,
            kkt_reg_number=fisc_res.kkt_reg_number,
            fiscal_doc_number=fisc_res.fiscal_doc_number,
            fiscal_doc_sign=fisc_res.fiscal_doc_sign,
            receipt_zip_b64=fisc_res.receipt_zip_b64,
            marking_check_result={"checks": marking_results},
        )
    doc_dict = doc.model_dump(mode="json")
    if not auth.can_view_cost:
        doc_dict = strip_v2_cost_fields(doc_dict)
    return {
        "document": doc_dict,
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
    fiscal_adapter: Annotated[FiscalAdapter, Depends(get_fiscal_adapter)],
) -> dict[str, Any]:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=payload.warehouse_id,
            )
    shift_ctx = await require_open_shift_context(pool, auth.tenant_id, payload.retail_shift_id)
    if (
        payload.warehouse_id != shift_ctx.warehouse_id
        or payload.organization_id != shift_ctx.organization_id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="POS return warehouse/organization does not match retail store of shift",
        )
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
        if payload.sync_id is not None:
            from bormosklad.modules.docs import service as docs_service

            existing_doc = await docs_service.get_document_by_sync_id(
                conn, auth.tenant_id, "retailsalesreturn", payload.sync_id
            )
            if existing_doc is not None:
                cur_rec = await conn.execute(
                    "SELECT * FROM fiscal_receipts "
                    "WHERE tenant_id = %s AND document_id = %s LIMIT 1",
                    (auth.tenant_id, existing_doc.id),
                )
                rec_row = await cur_rec.fetchone()
                doc_dict = existing_doc.model_dump(mode="json")
                if not auth.can_view_cost:
                    doc_dict = strip_v2_cost_fields(doc_dict)
                return {
                    "document": doc_dict,
                    "fiscal_receipt": (
                        FiscalReceiptRead.model_validate(
                            dict(zip([d[0] for d in cur_rec.description], rec_row, strict=True))
                        ).model_dump(mode="json")
                        if rec_row is not None and cur_rec.description is not None
                        else None
                    ),
                }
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
        fisc_res = await fiscal_adapter.fiscalize(
            FiscalReceiptRequest(
                tenant_id=auth.tenant_id,
                retail_shift_id=payload.retail_shift_id,
                document_id=doc.id,
                receipt_type="RETURN",
                total_minor=doc.sum_minor,
            )
        )
        receipt = await record_fiscal_receipt_in_tx(
            conn,
            auth.tenant_id,
            retail_shift_id=payload.retail_shift_id,
            document_id=doc.id,
            receipt_type="RETURN",
            total_minor=doc.sum_minor,
            fn_number=fisc_res.fn_number,
            kkt_reg_number=fisc_res.kkt_reg_number,
            fiscal_doc_number=fisc_res.fiscal_doc_number,
            fiscal_doc_sign=fisc_res.fiscal_doc_sign,
            receipt_zip_b64=fisc_res.receipt_zip_b64,
        )
    doc_dict = doc.model_dump(mode="json")
    if not auth.can_view_cost:
        doc_dict = strip_v2_cost_fields(doc_dict)
    return {
        "document": doc_dict,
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
    await _check_pos_shift_abac(pool, auth, payload.retail_shift_id)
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
    await _check_pos_shift_abac(pool, auth, payload.retail_shift_id)
    await require_open_shift(pool, auth.tenant_id, payload.retail_shift_id)
    return await record_fiscal_receipt(
        pool,
        auth.tenant_id,
        retail_shift_id=payload.retail_shift_id,
        document_id=None,
        receipt_type="CASH_OUT",
        total_minor=payload.amount_minor,
    )


@pos10_router.get(
    "/entity/retailstore",
    response_model=list[RetailStoreRead],
    dependencies=[Depends(require_scope("retail:read"))],
)
async def pos_list_retail_stores(pool: DbPoolDep, auth: AuthDep) -> list[RetailStoreRead]:
    allowed_wh: list[UUID] | None = None
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            emp = await check_employee_abac(
                conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
            )
            if emp.allowed_warehouse_ids:
                allowed_wh = emp.allowed_warehouse_ids
    return await list_retail_stores(pool, auth.tenant_id, allowed_warehouse_ids=allowed_wh)


@pos10_router.get(
    "/entity/retailshift",
    response_model=list[RetailShiftRead],
    dependencies=[Depends(require_scope("retail:read"))],
)
async def pos_list_retail_shifts(
    pool: DbPoolDep,
    auth: AuthDep,
    retail_store_id: UUID | None = None,
) -> list[RetailShiftRead]:
    allowed_wh: list[UUID] | None = None
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            emp = await check_employee_abac(
                conn, tenant_id=auth.tenant_id, employee_id=auth.actor_id
            )
            if emp.allowed_warehouse_ids:
                allowed_wh = emp.allowed_warehouse_ids
    return await list_retail_shifts(
        pool,
        auth.tenant_id,
        retail_store_id=retail_store_id,
        allowed_warehouse_ids=allowed_wh,
    )
