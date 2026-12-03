"""/api/v2/documents router with Idempotency-Key and cursor pagination."""

from __future__ import annotations

import re
from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from bormosklad.api.v2.deps import (
    AuthDep,
    DbPoolDep,
    mask_v2_payload,
    require_scope,
)
from bormosklad.core.db import fetch_all_sa, tenant_tx
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentRead, DocumentUpdate
from bormosklad.modules.docs.service import get_document
from bormosklad.modules.docs.tables import documents_table
from bormosklad.modules.iam.rbac import check_employee_abac
from bormosklad.modules.printing.service import render_document_pdf_bytes
from bormosklad.services.posting import create_document, delete_document, update_document

router = APIRouter(prefix="/documents", tags=["documents"])


def sanitize_filename(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]", "_", name)


class DocumentCursorPage(BaseModel):
    items: list[DocumentRead]
    next_cursor: UUID | None = None


@router.post(
    "",
    response_model=DocumentRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("docs:write"))],
)
async def api_create_document(
    payload: DocumentCreate,
    pool: DbPoolDep,
    auth: AuthDep,
    idempotency_key: Annotated[UUID | None, Header(alias="Idempotency-Key")] = None,
) -> DocumentRead | JSONResponse:
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=payload.warehouse_id,
                entity_department_id=payload.department_id,
                shared=payload.shared,
            )
    if payload.sync_id is None and idempotency_key is not None:
        payload = payload.model_copy(update={"sync_id": idempotency_key})
    doc = await create_document(pool, auth.tenant_id, payload)
    return mask_v2_payload(
        doc, can_view_cost=auth.can_view_cost, status_code=status.HTTP_201_CREATED
    )


@router.get(
    "",
    response_model=DocumentCursorPage,
    dependencies=[Depends(require_scope("docs:read"))],
)
async def api_list_documents(
    pool: DbPoolDep,
    auth: AuthDep,
    doc_type: Annotated[str | None, Query()] = None,
    after_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> DocumentCursorPage | JSONResponse:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        allowed_wh: list[UUID] | None = None
        emp_department_id: UUID | None = None
        if auth.actor_id is not None:
            emp = await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
            )
            if emp.allowed_warehouse_ids:
                allowed_wh = emp.allowed_warehouse_ids
            emp_department_id = emp.department_id

        stmt = sa.select(documents_table).where(
            documents_table.c.tenant_id == auth.tenant_id,
            documents_table.c.deleted_at.is_(None),
        )
        if allowed_wh is not None:
            stmt = stmt.where(
                sa.or_(
                    documents_table.c.warehouse_id.is_(None),
                    documents_table.c.warehouse_id
                    == sa.any_(sa.literal(allowed_wh, sa.ARRAY(sa.Uuid))),
                )
            )
        if emp_department_id is not None:
            stmt = stmt.where(
                sa.or_(
                    documents_table.c.shared.is_(True),
                    documents_table.c.department_id.is_(None),
                    documents_table.c.department_id == emp_department_id,
                )
            )
        if doc_type is not None:
            stmt = stmt.where(documents_table.c.doc_type == doc_type)
        if after_id is not None:
            stmt = stmt.where(documents_table.c.id < after_id)
        stmt = stmt.order_by(documents_table.c.id.desc()).limit(limit + 1)
        rows = await fetch_all_sa(conn, stmt)

    items = [DocumentRead.model_validate({**r, "positions": []}) for r in rows[:limit]]
    next_cursor = items[-1].id if len(rows) > limit and items else None
    page = DocumentCursorPage(items=items, next_cursor=next_cursor)
    return mask_v2_payload(page, can_view_cost=auth.can_view_cost)


@router.get(
    "/{document_id}",
    response_model=DocumentRead,
    dependencies=[Depends(require_scope("docs:read"))],
)
async def api_get_document(
    document_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> DocumentRead | JSONResponse:
    doc = await get_document(pool, auth.tenant_id, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=doc.warehouse_id,
                entity_department_id=doc.department_id,
                shared=doc.shared,
            )
    return mask_v2_payload(doc, can_view_cost=auth.can_view_cost)


@router.put(
    "/{document_id}",
    response_model=DocumentRead,
    dependencies=[Depends(require_scope("docs:write"))],
)
async def api_update_document(
    document_id: UUID,
    payload: DocumentUpdate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> DocumentRead | JSONResponse:
    if auth.actor_id is not None:
        existing = await get_document(pool, auth.tenant_id, document_id)
        if existing is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=existing.warehouse_id,
                entity_department_id=existing.department_id,
                shared=existing.shared,
            )
            if payload.warehouse_id is not None and payload.warehouse_id != existing.warehouse_id:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=payload.warehouse_id,
                    entity_department_id=existing.department_id,
                    shared=existing.shared,
                )
    doc = await update_document(pool, auth.tenant_id, document_id, payload)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    return mask_v2_payload(doc, can_view_cost=auth.can_view_cost)


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("docs:delete"))],
)
async def api_delete_document(
    document_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> None:
    if auth.actor_id is not None:
        existing = await get_document(pool, auth.tenant_id, document_id)
        if existing is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=existing.warehouse_id,
                entity_department_id=existing.department_id,
                shared=existing.shared,
            )
    deleted = await delete_document(pool, auth.tenant_id, document_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")


@router.get(
    "/{document_id}/print",
    dependencies=[Depends(require_scope("docs:read"))],
)
async def api_print_document(
    document_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
    template: Annotated[str, Query()] = "upd",
) -> Response:
    doc = await get_document(pool, auth.tenant_id, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    if auth.actor_id is not None:
        async with tenant_tx(pool, auth.tenant_id) as conn:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=doc.warehouse_id,
                entity_department_id=doc.department_id,
                shared=doc.shared,
            )
    pdf_bytes = render_document_pdf_bytes(
        template,
        doc.model_dump(mode="json"),
        can_view_cost=auth.can_view_cost,
    )
    safe_name = sanitize_filename(f"{template}-{doc.doc_number}.pdf")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{safe_name}"'},
    )
