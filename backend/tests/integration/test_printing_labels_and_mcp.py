"""Integration tests for P2-07 (ZPL/TSPL labels & Print Agent) and P2-09 (MCP server)."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import create_db_pool
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, OrganizationCreate, WarehouseCreate
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_organization,
    create_warehouse,
)
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.printing.print_agent import generate_thermal_label
from bormosklad.services.posting import create_document
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_zpl_tspl_labels_and_mcp_server(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    zpl = generate_thermal_label(
        lang="zpl",
        title="Coffee 1kg",
        barcode_data="010460000000000121abc",
        price_text="1250 RUB",
        barcode_type="datamatrix",
        dpi=300,
    )
    assert "^PW696" in zpl
    assert "^BXN,4,200,0,0,6,~" in zpl
    assert "^FH\\^FD~1010460000000000121abc^FS" in zpl

    tspl = generate_thermal_label(
        lang="tspl",
        title="Coffee 1kg",
        barcode_data="4600000000012",
        barcode_type="ean13",
    )
    assert "SIZE 58 mm,40 mm" in tspl
    assert 'BARCODE 32,80,"EAN13"' in tspl

    app = create_app()
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    async with pool:
        app.state.db_pool = pool
        tenant = await create_tenant(
            pool, TenantCreate(slug=f"mcp-{uuid7().hex[:8]}", name="MCP Tenant")
        )
        try:
            wh = await create_warehouse(pool, tenant.id, WarehouseCreate(name="MCP WH"))
            org = await create_organization(pool, tenant.id, OrganizationCreate(name="Org MCP"))
            sku = await create_assortment(pool, tenant.id, AssortmentCreate(name="Tea"))
            await create_document(
                pool,
                tenant.id,
                DocumentCreate(
                    doc_type="supply",
                    doc_number="MCP-SUP-1",
                    applicable=True,
                    organization_id=org.id,
                    warehouse_id=wh.id,
                    positions=[
                        DocumentLineCreate(
                            assortment_id=sku.id,
                            quantity=Qty(Decimal("5")),
                            price_minor=MinorMoney(100_0000),
                        )
                    ],
                ),
            )

            restricted_tok = issue_scoped_token(tenant_id=tenant.id, can_view_cost=False)
            headers = {"Authorization": f"Bearer {restricted_tok}"}

            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
                # initialize & ping (MCP 2026-07-28)
                r_init = await c.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 0, "method": "initialize"},
                    headers=headers,
                )
                assert r_init.status_code == 200
                assert r_init.json()["result"]["protocolVersion"] == "2026-07-28"

                r_ping = await c.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 10, "method": "ping"},
                    headers=headers,
                )
                assert r_ping.status_code == 200

                # tools/list
                r_list = await c.post(
                    "/mcp",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    headers=headers,
                )
                assert r_list.status_code == 200
                tools_list = r_list.json()["result"]["tools"]
                assert len(tools_list) == 5
                assert any(t["name"] == "get_bridge_status_and_cogs" for t in tools_list)
                assert tools_list[0]["annotations"]["readOnlyHint"] is True

                # get_stock_balances with can_view_cost=False -> explicit RESTRICTED marker
                r_stock = await c.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "get_stock_balances", "arguments": {}},
                    },
                    headers=headers,
                )
                assert r_stock.status_code == 200
                res_payload = r_stock.json()["result"]
                assert res_payload["isError"] is False
                assert "RESTRICTED" in res_payload["structuredContent"]["items"][0]["total_cost"]

                # create_draft_document -> always applicable=False + audit_events
                r_draft = await c.post(
                    "/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "create_draft_document",
                            "arguments": {
                                "doc_type": "customerorder",
                                "doc_number": "MCP-CO-1",
                                "organization_id": str(org.id),
                            },
                        },
                    },
                    headers=headers,
                )
                assert r_draft.status_code == 200
                draft_res = r_draft.json()["result"]["structuredContent"]
                assert draft_res["applicable"] is False
        finally:
            async with admin_pool.connection() as conn, conn.transaction():
                await conn.execute("DELETE FROM audit_events WHERE tenant_id = %s", (tenant.id,))
                await conn.execute(
                    "DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,)
                )
                await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
                await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
