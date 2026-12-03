"""FastAPI JSON-RPC /mcp endpoint exposing the built-in BormoSklad MCP server."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from bormosklad.api.v2.deps import AuthDep, DbPoolDep
from bormosklad.modules.integrations.mcp.server import MCP_TOOLS, execute_mcp_tool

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

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": MCP_TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        args: dict[str, Any] = params.get("arguments") or {}
        res = await execute_mcp_tool(
            pool,
            tenant_id=auth.tenant_id,
            actor_id=auth.actor_id,
            can_view_cost=auth.can_view_cost,
            tool_name=tool_name,
            arguments=args,
        )
        return {"jsonrpc": "2.0", "id": rpc_id, "result": res}

    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }
