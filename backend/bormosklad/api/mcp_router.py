"""FastAPI JSON-RPC /mcp endpoint exposing the built-in BormoSklad MCP server (2026-07-28)."""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import ValidationError

from bormosklad import __version__
from bormosklad.api.v2.deps import AuthDep, DbPoolDep, has_scope
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError, PermissionDeniedError
from bormosklad.modules.docs.schemas import DocType, DocumentCreate
from bormosklad.modules.iam.rbac import check_employee_abac, record_audit_event
from bormosklad.modules.integrations.mcp.server import (
    MCP_PROTOCOL_VERSION,
    MCP_TOOLS,
    execute_mcp_tool,
)
from bormosklad.services.posting import create_document_in_tx

mcp_router = APIRouter(prefix="/mcp", tags=["mcp"])


@mcp_router.post("", response_model=None)
async def mcp_rpc(
    request: Request,
    pool: DbPoolDep,
    auth: AuthDep,
) -> dict[str, Any] | Response:
    try:
        body_raw: Any = await request.json()
    except (ValueError, TypeError):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32700, "message": "Parse error"},
        }
    if not isinstance(body_raw, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    body: dict[str, Any] = cast("dict[str, Any]", body_raw)
    rpc_id = body.get("id")
    method = str(body.get("method", ""))
    params: dict[str, Any] = body.get("params") or {}

    if method == "notifications/initialized":
        return Response(status_code=status.HTTP_202_ACCEPTED)

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "bormosklad-mcp", "version": __version__},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        args: dict[str, Any] = params.get("arguments") or {}
        tool_scope_map = {
            "get_stock_balances": "inventory:read",
            "get_profitability_summary": "reporting:read",
            "list_orders": "docs:read",
            "create_draft_document": "docs:write",
            "get_bridge_status_and_cogs": "integrations:read",
        }
        required_scope = tool_scope_map.get(tool_name)
        if required_scope is not None and not has_scope(auth, required_scope):
            raise PermissionDeniedError(f"Missing required scope: {required_scope}")
        allowed_wh_ids: list[UUID] | None = None
        emp_dept_id: UUID | None = None
        try:
            if auth.actor_id is not None and tool_name in tool_scope_map:
                wh_arg = args.get("warehouse_id")
                wh_uuid = UUID(str(wh_arg)) if wh_arg is not None else None
                async with tenant_tx(pool, auth.tenant_id) as conn:
                    emp = await check_employee_abac(
                        conn,
                        tenant_id=auth.tenant_id,
                        employee_id=auth.actor_id,
                        warehouse_id=wh_uuid,
                    )
                if emp.allowed_warehouse_ids:
                    allowed_wh_ids = emp.allowed_warehouse_ids
                emp_dept_id = emp.department_id
            if tool_name == "create_draft_document":
                doc_type: DocType = args["doc_type"]
                doc_create = DocumentCreate(
                    doc_type=doc_type,
                    doc_number=str(args["doc_number"]),
                    organization_id=UUID(str(args["organization_id"])),
                    warehouse_id=UUID(str(args["warehouse_id"]))
                    if args.get("warehouse_id") is not None
                    else None,
                    department_id=emp_dept_id,
                    applicable=False,
                    positions=[],
                )
                async with tenant_tx(pool, auth.tenant_id) as conn:
                    created = await create_document_in_tx(conn, auth.tenant_id, doc_create)
                    await record_audit_event(
                        conn,
                        tenant_id=auth.tenant_id,
                        actor_id=auth.actor_id,
                        entity_type=created.doc_type,
                        entity_id=created.id,
                        action="mcp_draft_create",
                    )
                res: dict[str, Any] = {
                    "id": str(created.id),
                    "doc_type": created.doc_type,
                    "doc_number": created.doc_number,
                    "applicable": False,
                }
            else:
                res = await execute_mcp_tool(
                    pool,
                    tenant_id=auth.tenant_id,
                    actor_id=auth.actor_id,
                    can_view_cost=auth.can_view_cost,
                    tool_name=tool_name,
                    arguments=args,
                    allowed_warehouse_ids=allowed_wh_ids,
                    emp_department_id=emp_dept_id,
                )
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False)}],
                    "structuredContent": res,
                    "isError": False,
                    "resultType": "complete",
                },
            }
        except (KeyError, ValueError, TypeError, ValidationError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32602, "message": f"Invalid params: {exc}"},
            }
        except BormoSkladError as exc:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": exc.message}],
                    "isError": True,
                    "resultType": "complete",
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }
