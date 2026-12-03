"""/api/v2/documents router with Idempotency-Key and cursor pagination."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Header, HTTPException, Query, Response, status
from pydantic import BaseModel

from bormosklad.api.v2.deps import AuthDep, DbPoolDep
from bormosklad.core.db import fetch_all_sa, tenant_tx
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentRead, DocumentUpdate
from bormosklad.modules.docs.service import get_document
from bormosklad.modules.docs.tables import documents_table
from bormosklad.modules.printing.service import render_document_pdf_bytes
from bormosklad.services.posting import create_document, delete_document, update_document

router = APIRouter(prefix="/documents", tags=["documents"])


class DocumentCursorPage(BaseModel):
    items: list[DocumentRead]
    next_cursor: UUID | None = None


@router.post("", response_model=DocumentRead, status_code=status.HTTP_201_CREATED)
async def api_create_document(
    payload: DocumentCreate,
    pool: DbPoolDep,
    auth: AuthDep,
    idempotency_key: Annotated[UUID | None, Header(alias="Idempotency-Key")] = None,
) -> DocumentRead:
    if payload.sync_id is None and idempotency_key is not None:
        payload = payload.model_copy(update={"sync_id": idempotency_key})
    return await create_document(pool, auth.tenant_id, payload)


@router.get("", response_model=DocumentCursorPage)
async def api_list_documents(
    pool: DbPoolDep,
    auth: AuthDep,
    doc_type: Annotated[str | None, Query()] = None,
    after_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> DocumentCursorPage:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        stmt = sa.select(documents_table).where(
            documents_table.c.tenant_id == auth.tenant_id,
            documents_table.c.deleted_at.is_(None),
        )
        if doc_type is not None:
            stmt = stmt.where(documents_table.c.doc_type == doc_type)
        if after_id is not None:
            stmt = stmt.where(documents_table.c.id < after_id)
        stmt = stmt.order_by(documents_table.c.id.desc()).limit(limit + 1)
        rows = await fetch_all_sa(conn, stmt)

    items = [DocumentRead.model_validate({**r, "positions": []}) for r in rows[:limit]]
    next_cursor = items[-1].id if len(rows) > limit and items else None
    return DocumentCursorPage(items=items, next_cursor=next_cursor)


@router.get("/{document_id}", response_model=DocumentRead)
async def api_get_document(
    document_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> DocumentRead:
    doc = await get_document(pool, auth.tenant_id, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    return doc


@router.put("/{document_id}", response_model=DocumentRead)
async def api_update_document(
    document_id: UUID,
    payload: DocumentUpdate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> DocumentRead:
    doc = await update_document(pool, auth.tenant_id, document_id, payload)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    return doc


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def api_delete_document(
    document_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> None:
    deleted = await delete_document(pool, auth.tenant_id, document_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")


@router.get("/{document_id}/print")
async def api_print_document(
    document_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
    template: Annotated[str, Query()] = "upd",
) -> Response:
    doc = await get_document(pool, auth.tenant_id, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    pdf_bytes = render_document_pdf_bytes(
        template,
        doc.model_dump(mode="json"),
        can_view_cost=auth.can_view_cost,
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{template}-{doc.doc_number}.pdf"'},
    )
