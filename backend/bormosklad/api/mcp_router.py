"""FastAPI JSON-RPC /mcp endpoint exposing the built-in BormoSklad MCP server (2026-07-28)."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import ValidationError

from bormosklad import __version__
from bormosklad.api.v2.deps import AuthDep, DbPoolDep
from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError
from bormosklad.modules.docs.schemas import DocType, DocumentCreate
from bormosklad.modules.iam.rbac import record_audit_event
from bormosklad.modules.integrations.mcp.server import (
    MCP_PROTOCOL_VERSION,
    MCP_TOOLS,
    execute_mcp_tool,
)
from bormosklad.services.posting import create_document

mcp_router = APIRouter(prefix="/mcp", tags=["mcp"])


@mcp_router.post("")
async def mcp_rpc(
    request: Request,
    pool: DbPoolDep,
    auth: AuthDep,
) -> dict[str, Any]:
    body: dict[str, Any] = await request.json()
    rpc_id = body.get("id")
    method = str(body.get("method", ""))
    params: dict[str, Any] = body.get("params") or {}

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
        try:
            if tool_name == "create_draft_document":
                doc_type: DocType = args["doc_type"]
                doc_create = DocumentCreate(
                    doc_type=doc_type,
                    doc_number=str(args["doc_number"]),
                    organization_id=UUID(str(args["organization_id"])),
                    applicable=False,
                    positions=[],
                )
                created = await create_document(pool, auth.tenant_id, doc_create)
                async with tenant_tx(pool, auth.tenant_id) as conn:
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
