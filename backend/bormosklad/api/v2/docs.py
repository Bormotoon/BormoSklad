"""/api/v2/documents router with Idempotency-Key and cursor pagination."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from bormosklad.api.v2.deps import (
    AuthDep,
    DbPoolDep,
    mask_v2_payload,
    require_scope,
)
from bormosklad.core.db import fetch_all_sa, tenant_tx
from bormosklad.core.errors import BormoSkladError
from bormosklad.modules.catalog.files_service import (
    EntityFileCreate,
    EntityFileMeta,
    delete_entity_file,
    list_entity_files,
    save_entity_file,
)
from bormosklad.modules.docs import service as docs_service
from bormosklad.modules.docs.scenarios import ScenarioCreate, ScenarioRead, create_scenario
from bormosklad.modules.docs.schemas import (
    DocumentCreate,
    DocumentRead,
    DocumentStateCreate,
    DocumentStateRead,
    DocumentUpdate,
)
from bormosklad.modules.docs.service import (
    create_document_state,
    get_document,
    list_document_states,
)
from bormosklad.modules.docs.tables import documents_table
from bormosklad.modules.iam import service as iam_service
from bormosklad.modules.iam.rbac import check_employee_abac, enforce_closed_period
from bormosklad.modules.integrations.edo.upd503 import export_upd_503_xml
from bormosklad.modules.printing.service import (
    enrich_document_for_print,
    render_document_pdf_bytes,
)
from bormosklad.services.posting import (
    create_document,
    delete_document,
    delete_document_in_tx,
    update_document,
)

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
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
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
            if payload.target_wh_id is not None and payload.target_wh_id != payload.warehouse_id:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=payload.target_wh_id,
                    entity_department_id=payload.department_id,
                    shared=payload.shared,
                )
    if payload.sync_id is None and idempotency_key:
        try:
            idem_uuid = UUID(idempotency_key)
        except ValueError:
            idem_uuid = uuid5(NAMESPACE_URL, f"idempotency:{auth.tenant_id}:{idempotency_key}")
        payload = payload.model_copy(update={"sync_id": idem_uuid})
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
        if auth.actor_id is not None:
            if emp_department_id is not None:
                stmt = stmt.where(
                    sa.or_(
                        documents_table.c.shared.is_(True),
                        documents_table.c.department_id.is_(None),
                        documents_table.c.department_id == emp_department_id,
                    )
                )
            else:
                stmt = stmt.where(
                    sa.or_(
                        documents_table.c.shared.is_(True),
                        documents_table.c.department_id.is_(None),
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


@router.post(
    "/states",
    response_model=DocumentStateRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("docs:write"))],
)
async def api_create_document_state(
    payload: DocumentStateCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> DocumentStateRead:
    return await create_document_state(pool, auth.tenant_id, payload)


@router.get(
    "/states",
    response_model=list[DocumentStateRead],
    dependencies=[Depends(require_scope("docs:read"))],
)
async def api_list_document_states(
    pool: DbPoolDep,
    auth: AuthDep,
    doc_type: Annotated[str | None, Query()] = None,
) -> list[DocumentStateRead]:
    return await list_document_states(pool, auth.tenant_id, doc_type=doc_type)


@router.post(
    "/scenarios",
    response_model=ScenarioRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("docs:write"))],
)
async def api_create_scenario(
    payload: ScenarioCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> ScenarioRead:
    return await create_scenario(pool, auth.tenant_id, payload)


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
            if payload.target_wh_id is not None and payload.target_wh_id != existing.target_wh_id:
                await check_employee_abac(
                    conn,
                    tenant_id=auth.tenant_id,
                    employee_id=auth.actor_id,
                    warehouse_id=payload.target_wh_id,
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
    async with tenant_tx(pool, auth.tenant_id) as conn:
        if auth.actor_id is not None:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=doc.warehouse_id,
                entity_department_id=doc.department_id,
                shared=doc.shared,
            )
        enriched_doc = await enrich_document_for_print(
            conn, auth.tenant_id, doc.model_dump(mode="json")
        )
    pdf_bytes = render_document_pdf_bytes(
        template,
        enriched_doc,
        can_view_cost=auth.can_view_cost,
    )
    safe_name = sanitize_filename(f"{template}-{doc.doc_number}.pdf")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{safe_name}"'},
    )


@router.get(
    "/{document_id}/edo/upd503",
    dependencies=[Depends(require_scope("docs:read"))],
)
async def api_export_document_upd503(
    document_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> Response:
    doc = await get_document(pool, auth.tenant_id, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    async with tenant_tx(pool, auth.tenant_id) as conn:
        if auth.actor_id is not None:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=doc.warehouse_id,
                entity_department_id=doc.department_id,
                shared=doc.shared,
            )
        enriched_doc = await enrich_document_for_print(
            conn, auth.tenant_id, doc.model_dump(mode="json")
        )
    filename, xml_bytes = export_upd_503_xml(enriched_doc, can_view_cost=auth.can_view_cost)
    safe_name = sanitize_filename(filename)
    return Response(
        content=xml_bytes,
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}"'},
    )


@router.post(
    "/{document_id}/trash",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("docs:delete"))],
)
async def api_trash_document(
    document_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> None:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        tenant = await iam_service.get_tenant_by_id(conn, auth.tenant_id)
        if tenant is not None and not tenant.trash_enabled:
            raise BormoSkladError("Trash is disabled for this tenant", code=1051)
        existing = await docs_service.get_document_by_id(conn, auth.tenant_id, document_id)
        if existing is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
        if auth.actor_id is not None:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=existing.warehouse_id,
                entity_department_id=existing.department_id,
                shared=existing.shared,
            )
        ok = await delete_document_in_tx(conn, auth.tenant_id, document_id)
    if not ok:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")


@router.post(
    "/{document_id}/restore",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("docs:write"))],
)
async def api_restore_document(
    document_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> None:
    async with tenant_tx(pool, auth.tenant_id) as conn:
        cur = await conn.execute(
            """
            SELECT doc_type, moment, warehouse_id, department_id, shared
            FROM documents
            WHERE tenant_id = %s AND id = %s AND deleted_at IS NOT NULL
            """,
            (auth.tenant_id, document_id),
        )
        row = await cur.fetchone()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
        if auth.actor_id is not None:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=row[2],
                entity_department_id=row[3],
                shared=bool(row[4]),
            )
        await enforce_closed_period(conn, auth.tenant_id, str(row[0]), row[1])
        await conn.execute(
            """
            UPDATE documents
            SET deleted_at = NULL, applicable = FALSE, updated_at = %s
            WHERE tenant_id = %s AND id = %s AND deleted_at IS NOT NULL
            """,
            (datetime.now(UTC), auth.tenant_id, document_id),
        )


@router.get(
    "/{document_id}/files",
    response_model=list[EntityFileMeta],
    dependencies=[Depends(require_scope("docs:read"))],
)
async def api_list_document_files(
    document_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> list[EntityFileMeta]:
    return await list_entity_files(
        pool, auth.tenant_id, entity_type="document", entity_id=document_id
    )


@router.post(
    "/{document_id}/files",
    response_model=EntityFileMeta,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_scope("docs:write"))],
)
async def api_upload_document_file(
    document_id: UUID,
    payload: EntityFileCreate,
    pool: DbPoolDep,
    auth: AuthDep,
) -> EntityFileMeta:
    try:
        return await save_entity_file(
            pool,
            auth.tenant_id,
            entity_type="document",
            entity_id=document_id,
            payload=payload,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.delete(
    "/{document_id}/files/{file_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_scope("docs:write"))],
)
async def api_delete_document_file(
    document_id: UUID,
    file_id: UUID,
    pool: DbPoolDep,
    auth: AuthDep,
) -> None:
    deleted = await delete_entity_file(
        pool,
        auth.tenant_id,
        entity_type="document",
        entity_id=document_id,
        file_id=file_id,
    )
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")


@router.get(
    "/files/{file_id}/download",
    dependencies=[Depends(require_scope("docs:read"))],
)
async def api_download_document_file(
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
    if meta.entity_type != "document":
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
