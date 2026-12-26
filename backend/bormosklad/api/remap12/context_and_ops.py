"""Remap 1.2 /trash, /restore, /audit, /async, and /context/* endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

import bormosklad_core
from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.responses import JSONResponse

from bormosklad.api.auth import AuthContext
from bormosklad.api.remap12.meta import build_meta_array
from bormosklad.api.remap12.router import (
    DOC_TYPES,
    check_rate_limit_db,
    get_remap_auth,
    remap_error_response,
)
from bormosklad.api.v2.deps import has_scope
from bormosklad.core.config import get_settings
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError, PermissionDeniedError
from bormosklad.modules.docs import service as docs_service
from bormosklad.modules.iam import service as iam_service
from bormosklad.modules.iam.rbac import (
    check_employee_abac,
    count_audit_events,
    get_async_task,
    list_audit_events,
    record_audit_event,
)
from bormosklad.modules.integrations.webhooks import WebhookCreate, create_webhook, list_webhooks
from bormosklad.services.posting import delete_document_in_tx

ops_router = APIRouter(tags=["remap1.2-ops"])


@ops_router.post("/entity/{entity_type}/{entity_id}/trash")
async def remap_trash_entity(
    entity_type: str,
    entity_id: UUID,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    x_lognex_webhook_disable: Annotated[
        str | None, Header(alias="X-Lognex-WebHook-Disable")
    ] = None,
) -> Response:
    req_scope = f"{'docs' if entity_type in DOC_TYPES else 'catalog'}:delete"
    if not has_scope(auth, req_scope):
        raise PermissionDeniedError(f"Missing required scope: {req_scope}")
    rl_headers = await check_rate_limit_db(request, auth)
    disable_webhooks = (x_lognex_webhook_disable or "").lower() == "true"
    pool = request.app.state.db_pool
    async with tenant_tx(pool, auth.tenant_id) as conn:
        tenant = await iam_service.get_tenant_by_id(conn, auth.tenant_id)
        if tenant is not None and not tenant.trash_enabled:
            raise BormoSkladError("Trash is disabled for this tenant", code=1051)
        existing = await docs_service.get_document_by_id(conn, auth.tenant_id, entity_id)
        if existing is None or existing.doc_type != entity_type:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND, "Not found", code=1021, headers=rl_headers
            )
        if auth.actor_id is not None:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=existing.warehouse_id,
                entity_department_id=existing.department_id,
                shared=existing.shared,
            )
        ok = await delete_document_in_tx(
            conn, auth.tenant_id, entity_id, disable_webhooks=disable_webhooks
        )
        if not ok:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND, "Not found", code=1021, headers=rl_headers
            )
        await record_audit_event(
            conn,
            tenant_id=auth.tenant_id,
            actor_id=auth.actor_id,
            entity_type=entity_type,
            entity_id=entity_id,
            action="trash",
        )
    return Response(status_code=status.HTTP_200_OK, headers=rl_headers)


@ops_router.post("/entity/{entity_type}/{entity_id}/restore")
async def remap_restore_entity(
    entity_type: str,
    entity_id: UUID,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
) -> Response:
    from bormosklad.modules.iam.rbac import enforce_closed_period

    req_scope = f"{'docs' if entity_type in DOC_TYPES else 'catalog'}:write"
    if not has_scope(auth, req_scope):
        raise PermissionDeniedError(f"Missing required scope: {req_scope}")
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    async with tenant_tx(pool, auth.tenant_id) as conn:
        doc_cur = await conn.execute(
            """
            SELECT doc_type, moment, warehouse_id, department_id, shared
            FROM documents
            WHERE tenant_id = %s AND id = %s AND deleted_at IS NOT NULL
            """,
            (auth.tenant_id, entity_id),
        )
        doc_row = await doc_cur.fetchone()
        if doc_row is None or str(doc_row[0]) != entity_type:
            return remap_error_response(
                status.HTTP_404_NOT_FOUND, "Not found in trash", code=1021, headers=rl_headers
            )
        if auth.actor_id is not None:
            await check_employee_abac(
                conn,
                tenant_id=auth.tenant_id,
                employee_id=auth.actor_id,
                warehouse_id=doc_row[2],
                entity_department_id=doc_row[3],
                shared=bool(doc_row[4]),
            )
        await enforce_closed_period(conn, auth.tenant_id, str(doc_row[0]), doc_row[1])
        await conn.execute(
            """
            UPDATE documents
            SET deleted_at = NULL, applicable = FALSE, updated_at = %s
            WHERE tenant_id = %s AND id = %s AND deleted_at IS NOT NULL
            """,
            (datetime.now(UTC), auth.tenant_id, entity_id),
        )
        await record_audit_event(
            conn,
            tenant_id=auth.tenant_id,
            actor_id=auth.actor_id,
            entity_type=entity_type,
            entity_id=entity_id,
            action="restore",
        )
    return Response(status_code=status.HTTP_200_OK, headers=rl_headers)


@ops_router.get("/audit")
async def remap_list_audit(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    filter_expr: Annotated[str | None, Query(alias="filter")] = None,
) -> JSONResponse:
    if not has_scope(auth, "iam:read"):
        raise PermissionDeniedError("Missing required scope: iam:read")
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    entity_type_filter: str | None = None
    actor_id_filter: UUID | None = None
    if filter_expr:
        for clause in bormosklad_core.parse_remap_filter(filter_expr):
            if clause.field == "entityType" and clause.operator == "=":
                entity_type_filter = clause.value
            elif clause.field in ("actorId", "uid") and clause.operator == "=":
                try:
                    actor_id_filter = UUID(clause.value)
                except ValueError as exc:
                    raise BormoSkladError("Invalid UUID in audit filter", code=1005) from exc
    total = await count_audit_events(
        pool,
        auth.tenant_id,
        entity_type=entity_type_filter,
        actor_id=actor_id_filter,
    )
    events = await list_audit_events(
        pool,
        auth.tenant_id,
        entity_type=entity_type_filter,
        actor_id=actor_id_filter,
        limit=limit,
        offset=offset,
    )
    base_url = get_settings().base_url
    return JSONResponse(
        content={
            "meta": build_meta_array(
                base_url,
                "audit",
                size=total,
                limit=limit,
                offset=offset,
            ),
            "rows": [e.model_dump(mode="json") for e in events],
        },
        headers=rl_headers,
    )


@ops_router.get("/async/{task_id}")
async def remap_get_async_task(
    task_id: UUID,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
) -> Response:
    if not (
        has_scope(auth, "reporting:read")
        or has_scope(auth, "docs:read")
        or has_scope(auth, "catalog:read")
        or has_scope(auth, "iam:read")
    ):
        raise PermissionDeniedError("Missing required read scope for async task")
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    task = await get_async_task(pool, auth.tenant_id, task_id)
    if task is None:
        return remap_error_response(
            status.HTTP_404_NOT_FOUND, "Async task not found", code=1021, headers=rl_headers
        )
    return JSONResponse(content=task.model_dump(mode="json"), headers=rl_headers)


@ops_router.get("/context/employee")
async def remap_context_employee(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
) -> JSONResponse:
    rl_headers = await check_rate_limit_db(request, auth)
    return JSONResponse(
        content={
            "id": str(auth.actor_id) if auth.actor_id else str(auth.tenant_id),
            "tenantId": str(auth.tenant_id),
            "canViewCost": auth.can_view_cost,
            "scopes": list(auth.scopes),
        },
        headers=rl_headers,
    )


@ops_router.get("/context/companysettings")
async def remap_context_company_settings(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
) -> JSONResponse:
    if not (
        has_scope(auth, "iam:read")
        or has_scope(auth, "catalog:read")
        or has_scope(auth, "docs:read")
    ):
        raise PermissionDeniedError("Missing required scope for companysettings")
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    async with pool.connection() as conn, conn.transaction():
        tenant = await iam_service.get_tenant_by_id(conn, auth.tenant_id)
    if tenant is None:
        return JSONResponse(content={}, headers=rl_headers)
    return JSONResponse(
        content={
            "name": tenant.name,
            "currency": tenant.base_currency,
            "timezone": tenant.timezone,
            "costingMethod": tenant.costing_method,
            "stockPolicy": tenant.stock_policy,
            "trashEnabled": tenant.trash_enabled,
            "closedPeriods": tenant.closed_periods,
        },
        headers=rl_headers,
    )


@ops_router.get("/entity/webhook")
@ops_router.get("/entity/webhookstock")
async def remap_list_webhooks(
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
) -> JSONResponse:
    if not has_scope(auth, "integrations:read"):
        raise PermissionDeniedError("Missing required scope: integrations:read")
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    hooks = await list_webhooks(pool, auth.tenant_id)
    if request.url.path.endswith("/webhookstock"):
        hooks = [h for h in hooks if h.entity_type == "webhookstock"]
    return JSONResponse(
        content={"rows": [h.model_dump(mode="json") for h in hooks]},
        headers=rl_headers,
    )


@ops_router.post("/entity/webhook")
@ops_router.post("/entity/webhookstock")
async def remap_create_webhook(
    payload: WebhookCreate,
    request: Request,
    auth: Annotated[AuthContext, Depends(get_remap_auth)],
) -> JSONResponse:
    if not has_scope(auth, "integrations:write"):
        raise PermissionDeniedError("Missing required scope: integrations:write")
    rl_headers = await check_rate_limit_db(request, auth)
    pool = request.app.state.db_pool
    eff_payload = (
        WebhookCreate(
            url=payload.url,
            action=payload.action,
            entity_type="webhookstock",
            secret=payload.secret,
        )
        if request.url.path.endswith("/webhookstock")
        else payload
    )
    hook = await create_webhook(pool, auth.tenant_id, eff_payload)
    return JSONResponse(content=hook.model_dump(mode="json"), headers=rl_headers)
