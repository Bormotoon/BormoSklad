"""Contract tests for MoySklad Remap 1.2 compatibility (/api/remap/1.2/)."""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import create_db_pool
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.iam.rbac import EmployeeCreate, RoleCreate, create_employee, create_role
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.contract
@pytest.mark.integration
async def test_remap12_full_contract_flow(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    app = create_app()
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    slug = f"remap-{uuid7().hex[-8:]}"
    tenant_id: UUID | None = None

    async with pool:
        app.state.db_pool = pool
        tenant = await create_tenant(pool, TenantCreate(slug=slug, name="Remap Tenant"))
        tenant_id = tenant.id
        admin_role = await create_role(
            pool,
            tenant_id,
            RoleCreate(name="Admin", can_view_cost=True, permissions={"scopes": ["*"]}),
        )
        await create_employee(
            pool,
            tenant_id,
            EmployeeCreate(
                name="Admin",
                login="admin",
                role_id=admin_role.id,
                can_view_cost=True,
                password="secret123",
            ),
        )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1. Basic Auth -> /security/token
            basic_b64 = base64.b64encode(f"admin@{slug}:secret123".encode()).decode()
            tok_r = await client.post(
                "/api/remap/1.2/security/token",
                headers={"Authorization": f"Basic {basic_b64}"},
            )
            assert tok_r.status_code == 200
            token = tok_r.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 2. Create organization, store, counterparty, product (with syncId)
            org = (
                await client.post(
                    "/api/remap/1.2/entity/organization",
                    json={"name": "OOO Remap"},
                    headers=headers,
                )
            ).json()
            store = (
                await client.post(
                    "/api/remap/1.2/entity/store",
                    json={"name": "Main Store"},
                    headers=headers,
                )
            ).json()
            agent = (
                await client.post(
                    "/api/remap/1.2/entity/counterparty",
                    json={"name": "Buyer 1", "inn": "7700112233", "phone": "+79991112233"},
                    headers=headers,
                )
            ).json()
            prod_sync = str(uuid7())
            prod = (
                await client.post(
                    "/api/remap/1.2/entity/product",
                    json={
                        "name": "Coffee Beans",
                        "code": "CB-01",
                        "buyPrice": {"value": 50_000},  # 500.00 RUB
                        "syncId": prod_sync,
                    },
                    headers=headers,
                )
            ).json()
            assert prod["buyPrice"]["value"] == 50_000

            # syncId idempotency
            prod_dup = (
                await client.post(
                    "/api/remap/1.2/entity/product",
                    json={"name": "Ignored", "syncId": prod_sync},
                    headers=headers,
                )
            ).json()
            assert prod_dup["id"] == prod["id"]

            # 3. PUT omitted vs explicit null
            cp_upd = (
                await client.put(
                    f"/api/remap/1.2/entity/counterparty/{agent['id']}",
                    json={"phone": None},
                    headers=headers,
                )
            ).json()
            assert cp_upd["phone"] is None
            assert cp_upd["inn"] == "7700112233"

            # 4. Bulk POST (2 items)
            bulk_r = await client.post(
                "/api/remap/1.2/entity/product",
                json=[{"name": "Bulk A"}, {"name": "Bulk B"}],
                headers=headers,
            )
            assert bulk_r.status_code == 200
            assert len(bulk_r.json()) == 2

            # 5. Supply + Demand with expand & filter
            sup_r = await client.post(
                "/api/remap/1.2/entity/supply",
                json={
                    "name": "SUP-R1",
                    "moment": "2026-05-01 10:00:00",
                    "applicable": True,
                    "organization": {"meta": org["meta"]},
                    "agent": {"meta": agent["meta"]},
                    "store": {"meta": store["meta"]},
                    "positions": [
                        {
                            "quantity": "10",
                            "price": 50_000,
                            "assortment": {"meta": prod["meta"]},
                        }
                    ],
                },
                headers=headers,
            )
            assert sup_r.status_code == 200
            assert "X-RateLimit-Remaining" in sup_r.headers

            dem_r = await client.post(
                "/api/remap/1.2/entity/demand",
                json={
                    "name": "DEM-R1",
                    "moment": "2026-05-01 12:00:00",
                    "applicable": True,
                    "organization": {"meta": org["meta"]},
                    "agent": {"meta": agent["meta"]},
                    "store": {"meta": store["meta"]},
                    "positions": [
                        {
                            "quantity": "3",
                            "price": 90_000,
                            "assortment": {"meta": prod["meta"]},
                        }
                    ],
                },
                headers=headers,
            )
            assert dem_r.status_code == 200
            assert dem_r.json()["positions"]["rows"][0]["cost"] == 150_000  # 3 * 500 RUB

            # Filter + expand
            list_dem = await client.get(
                "/api/remap/1.2/entity/demand",
                params={"filter": "name=DEM-R1;applicable=true", "expand": "agent,store"},
                headers=headers,
            )
            assert list_dem.status_code == 200
            rows = list_dem.json()["rows"]
            assert len(rows) == 1
            assert rows[0]["agent"]["name"] == "Buyer 1"
            assert rows[0]["store"]["name"] == "Main Store"

            # fields=stock
            list_prod = await client.get(
                "/api/remap/1.2/entity/product",
                params={"filter": "code~=CB", "fields": "stock"},
                headers=headers,
            )
            assert list_prod.status_code == 200
            assert list_prod.json()["rows"][0]["stock"] == 7

            # 6. Cost masking when can_view_cost=False
            restricted_token = issue_scoped_token(tenant_id=tenant.id, can_view_cost=False)
            masked_r = await client.get(
                "/api/remap/1.2/entity/demand",
                params={"expand": "agent,positions"},
                headers={"Authorization": f"Bearer {restricted_token}"},
            )
            assert masked_r.status_code == 200
            masked_row = masked_r.json()["rows"][0]
            assert "cost" not in masked_row["positions"]["rows"][0]

            # 7. P2-01 checks: GET /{id}, ~ vs ~=, OR-filter, expand=positions.assortment,
            #    {"errors": [...]} format, and X-RateLimit-* headers on reports
            dem_id = dem_r.json()["id"]
            single_doc = await client.get(
                f"/api/remap/1.2/entity/demand/{dem_id}",
                params={"expand": "positions.assortment"},
                headers=headers,
            )
            assert single_doc.status_code == 200
            assert "name" in single_doc.json()["positions"]["rows"][0]["assortment"]

            f_contains = await client.get(
                "/api/remap/1.2/entity/product",
                params={"filter": "name~Beans"},
                headers=headers,
            )
            assert f_contains.status_code == 200
            assert f_contains.json()["meta"]["size"] >= 1

            f_starts = await client.get(
                "/api/remap/1.2/entity/product",
                params={"filter": "name~=Beans"},
                headers=headers,
            )
            assert f_starts.status_code == 200
            assert f_starts.json()["meta"]["size"] == 0

            f_or = await client.get(
                "/api/remap/1.2/entity/product",
                params={"filter": "name=NonExistent;name=Coffee Beans"},
                headers=headers,
            )
            assert f_or.status_code == 200
            assert f_or.json()["meta"]["size"] == 1

            bad_filter = await client.get(
                "/api/remap/1.2/entity/product",
                params={"filter": "invalid_syntax"},
                headers=headers,
            )
            assert bad_filter.status_code == 400
            assert "errors" in bad_filter.json()

            rep_r = await client.get("/api/remap/1.2/report/stock/all", headers=headers)
            assert rep_r.status_code == 200
            assert "X-RateLimit-Remaining" in rep_r.headers

            # F3-05: MCP notifications/initialized -> 202, malformed JSON -> -32700
            mcp_notif = await client.post(
                "/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            assert mcp_notif.status_code == 202

            mcp_bad = await client.post(
                "/mcp",
                headers={**headers, "Content-Type": "application/json"},
                content=b"{not-valid-json",
            )
            assert mcp_bad.status_code == 200
            assert mcp_bad.json()["error"]["code"] == -32700

            # F3-05: Multi-hop expand (contract.agent) via batch_expand_entities
            from bormosklad.api.remap12.dataloader import batch_expand_entities
            from bormosklad.api.remap12.meta import build_meta
            from bormosklad.core.config import get_settings
            from bormosklad.core.db import tenant_tx
            from bormosklad.modules.catalog.schemas import ContractCreate, CounterpartyCreate
            from bormosklad.modules.catalog.service import create_contract, create_counterparty

            cp = await create_counterparty(pool, tenant_id, CounterpartyCreate(name="Expand Agent"))
            contract = await create_contract(
                pool,
                tenant_id,
                ContractCreate(
                    name="Contract 1",
                    counterparty_id=cp.id,
                    organization_id=UUID(str(org["id"])),
                ),
            )
            base_url = get_settings().base_url
            async with tenant_tx(pool, tenant_id) as conn:
                expanded = await batch_expand_entities(
                    conn,
                    tenant_id=tenant_id,
                    base_url=base_url,
                    rows=[{"contract": {"meta": build_meta(base_url, "contract", contract.id)}}],
                    expand_param="contract.agent",
                    limit=10,
                )
            assert expanded[0]["contract"]["agent"]["name"] == "Expand Agent"

            # R6-03.1: Bulk Upsert (update by id/meta + create new in one POST array)
            bulk_r = await client.post(
                "/api/remap/1.2/entity/product",
                headers=headers,
                json=[
                    {"id": prod["id"], "name": "Coffee Beans Updated"},
                    {"name": "Bulk New Tea", "code": "TEA-01"},
                ],
            )
            assert bulk_r.status_code == 200
            bulk_rows = bulk_r.json()
            assert len(bulk_rows) == 2
            assert bulk_rows[0]["id"] == prod["id"]
            assert bulk_rows[0]["name"] == "Coffee Beans Updated"
            tea_id = bulk_rows[1]["id"]

            # R6-03.2: Default archived=false filter on GET /entity/product
            arch_put = await client.put(
                f"/api/remap/1.2/entity/product/{tea_id}",
                headers=headers,
                json={"archived": True},
            )
            assert arch_put.status_code == 200
            assert arch_put.json()["archived"] is True

            list_default = await client.get("/api/remap/1.2/entity/product", headers=headers)
            assert list_default.status_code == 200
            default_ids = [r["id"] for r in list_default.json()["rows"]]
            assert prod["id"] in default_ids
            assert tea_id not in default_ids

            list_archived = await client.get(
                "/api/remap/1.2/entity/product",
                params={"filter": "archived=true"},
                headers=headers,
            )
            assert list_archived.status_code == 200
            assert any(r["id"] == tea_id for r in list_archived.json()["rows"])

            # R6-03.3: groupBy on /entity/assortment and /report/stock/all
            grp_assort = await client.get(
                "/api/remap/1.2/entity/assortment",
                params={"groupBy": "product"},
                headers=headers,
            )
            assert grp_assort.status_code == 200
            grp_stock = await client.get(
                "/api/remap/1.2/report/stock/all",
                params={"groupBy": "variant"},
                headers=headers,
            )
            assert grp_stock.status_code == 200
            grp_bad = await client.get(
                "/api/remap/1.2/report/stock/all",
                params={"groupBy": "bad_group"},
                headers=headers,
            )
            assert grp_bad.status_code == 400

            # R6-03.4: /audit pagination, meta, and filter
            from bormosklad.modules.iam.rbac import record_audit_event

            async with tenant_tx(pool, tenant_id) as conn:
                await record_audit_event(
                    conn,
                    tenant_id=tenant_id,
                    actor_id=None,
                    entity_type="product",
                    entity_id=UUID(str(prod["id"])),
                    action="update",
                )
                await record_audit_event(
                    conn,
                    tenant_id=tenant_id,
                    actor_id=None,
                    entity_type="demand",
                    entity_id=UUID(str(prod["id"])),
                    action="create",
                )
            audit_r = await client.get(
                "/api/remap/1.2/audit",
                params={"limit": 1, "offset": 0, "filter": "entityType=product"},
                headers=headers,
            )
            assert audit_r.status_code == 200
            audit_data = audit_r.json()
            assert "meta" in audit_data
            assert audit_data["meta"]["limit"] == 1
            assert audit_data["meta"]["offset"] == 0
            assert audit_data["meta"]["size"] >= 1
            assert len(audit_data["rows"]) == 1
            assert audit_data["rows"][0]["entity_type"] == "product"

            # Phase 5 Remap 1.2 document types + PDF export
            inv_out_r = await client.post(
                "/api/remap/1.2/entity/invoiceout",
                json={
                    "name": "INV-R12-1",
                    "applicable": True,
                    "organization": org,
                    "agent": agent,
                    "store": store,
                    "positions": [
                        {
                            "assortment": prod,
                            "quantity": 1,
                            "price": 150000,
                        }
                    ],
                },
                headers=headers,
            )
            assert inv_out_r.status_code in (200, 201), inv_out_r.text
            inv_out_id = inv_out_r.json()["id"]
            pdf_inv = await client.post(
                f"/api/remap/1.2/entity/invoiceout/{inv_out_id}/export",
                params={"embeddedtemplate": "invoice"},
                headers=headers,
            )
            assert pdf_inv.status_code == 200
            assert pdf_inv.headers["content-type"] == "application/pdf"
            assert pdf_inv.content.startswith(b"%PDF")

            xml_inv = await client.post(
                f"/api/remap/1.2/entity/invoiceout/{inv_out_id}/export",
                params={"embeddedtemplate": "upd503_xml"},
                headers=headers,
            )
            assert xml_inv.status_code == 200
            assert "application/xml" in xml_inv.headers["content-type"]
            assert 'ВерсФорм="5.03"' in xml_inv.text

            pl_r = await client.post(
                "/api/remap/1.2/entity/pricelist",
                json={
                    "name": "PL-R12-1",
                    "applicable": True,
                    "organization": org,
                    "positions": [
                        {
                            "assortment": prod,
                            "quantity": 1,
                            "price": 250000,
                        }
                    ],
                },
                headers=headers,
            )
            assert pl_r.status_code in (200, 201), pl_r.text
            pl_id = pl_r.json()["id"]
            pdf_pl = await client.post(
                f"/api/remap/1.2/entity/pricelist/{pl_id}/export",
                params={"embeddedtemplate": "pricelist"},
                headers=headers,
            )
            assert pdf_pl.status_code == 200
            assert pdf_pl.content.startswith(b"%PDF")

    async with admin_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM contracts WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM counterparties WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM employees WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM roles WHERE tenant_id = %s", (tenant_id,))
        await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))


@pytest.mark.contract
async def test_f7_remap12_16_entities_search_gzip_metaarray(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="F7 Remap Corp", slug=f"f7-rm-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id
    tok = issue_scoped_token(tenant_id=t_id, scopes=("*",))
    headers = {"Authorization": f"Bearer {tok}", "Accept-Encoding": "gzip"}
    app = create_app()
    app.state.db_pool = app_pool

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # 1. Core reference entities: folder, pricetype, project, group, customentity, emp
        r_folder = await client.post(
            "/api/remap/1.2/entity/productfolder", headers=headers, json={"name": "Фрукты"}
        )
        assert r_folder.status_code == 200
        r_pt = await client.post(
            "/api/remap/1.2/entity/pricetype", headers=headers, json={"name": "Опт"}
        )
        assert r_pt.status_code == 200
        r_proj = await client.post(
            "/api/remap/1.2/entity/project", headers=headers, json={"name": "Альфа"}
        )
        assert r_proj.status_code == 200
        r_grp = await client.post(
            "/api/remap/1.2/entity/group", headers=headers, json={"name": "Отдел продаж"}
        )
        assert r_grp.status_code == 200
        r_ce = await client.post(
            "/api/remap/1.2/entity/customentity", headers=headers, json={"name": "Цвет"}
        )
        assert r_ce.status_code == 200
        r_emp = await client.post(
            "/api/remap/1.2/entity/employee",
            headers=headers,
            json={"name": "Иван", "uid": f"ivan-{uuid7().hex[-4:]}", "email": "i@example.com"},
        )
        assert r_emp.status_code == 200
        assert "password_hash" not in r_emp.json()

        # 2. Create org, store, cp, product, contract, retailstore, retailshift, processingplan
        r_org = await client.post(
            "/api/remap/1.2/entity/organization", headers=headers, json={"name": "ООО F7"}
        )
        assert r_org.status_code == 200
        org_ref = {"meta": r_org.json()["meta"]}

        r_st = await client.post(
            "/api/remap/1.2/entity/store", headers=headers, json={"name": "Склад F7"}
        )
        assert r_st.status_code == 200
        st_ref = {"meta": r_st.json()["meta"]}

        r_cp = await client.post(
            "/api/remap/1.2/entity/counterparty",
            headers=headers,
            json={"name": "УникальныйПокупатель777", "inn": "7799887766"},
        )
        assert r_cp.status_code == 200
        cp_ref = {"meta": r_cp.json()["meta"]}

        r_ctr = await client.post(
            "/api/remap/1.2/entity/contract",
            headers=headers,
            json={"name": "Договор F7", "ownAgent": org_ref, "agent": cp_ref},
        )
        assert r_ctr.status_code == 200

        r_rs = await client.post(
            "/api/remap/1.2/entity/retailstore",
            headers=headers,
            json={"name": "Касса 1", "store": st_ref, "organization": org_ref},
        )
        assert r_rs.status_code == 200
        rs_ref = {"meta": r_rs.json()["meta"]}

        r_sh = await client.post(
            "/api/remap/1.2/entity/retailshift",
            headers=headers,
            json={"retailStore": rs_ref, "openingCash": 100000},
        )
        assert r_sh.status_code == 200

        r_pp = await client.post(
            "/api/remap/1.2/entity/processingplan",
            headers=headers,
            json={"name": "Техкарта 1", "materials": [], "products": []},
        )
        assert r_pp.status_code == 200

        # 3. Finance entities: paymentin, paymentout, cashin, cashout
        for fin_et in ("paymentin", "paymentout", "cashin", "cashout"):
            r_fin = await client.post(
                f"/api/remap/1.2/entity/{fin_et}",
                headers=headers,
                json={
                    "name": f"{fin_et}-1",
                    "organization": org_ref,
                    "agent": cp_ref,
                    "sum": 50000,
                },
            )
            assert r_fin.status_code == 200, f"{fin_et} create failed: {r_fin.text}"
            r_flist = await client.get(f"/api/remap/1.2/entity/{fin_et}", headers=headers)
            assert r_flist.status_code == 200
            assert len(r_flist.json()["rows"]) >= 1

        # 4. ?search= on counterparty + lightweight MetaArray on demand list
        r_srch = await client.get(
            "/api/remap/1.2/entity/counterparty",
            params={"search": "УникальныйПокупатель777"},
            headers=headers,
        )
        assert r_srch.status_code == 200
        assert len(r_srch.json()["rows"]) == 1

        r_prod = await client.post(
            "/api/remap/1.2/entity/product",
            headers=headers,
            json={"name": "Товар F7", "code": "F7-CODE", "article": "F7-ART"},
        )
        assert r_prod.status_code == 200
        p_ref = {"meta": r_prod.json()["meta"]}

        r_bnd = await client.post(
            "/api/remap/1.2/entity/bundle",
            headers=headers,
            json={"name": "Комплект F7"},
        )
        assert r_bnd.status_code == 200
        bnd_id = r_bnd.json()["id"]
        r_bc = await client.post(
            f"/api/remap/1.2/entity/bundle/{bnd_id}/components",
            headers=headers,
            json={"rows": [{"quantity": 2, "assortment": p_ref}]},
        )
        assert r_bc.status_code == 200
        assert len(r_bc.json()["rows"]) == 1

        r_dem = await client.post(
            "/api/remap/1.2/entity/demand",
            headers=headers,
            json={
                "name": "DEM-F7-META",
                "applicable": False,
                "organization": org_ref,
                "store": st_ref,
                "agent": cp_ref,
                "positions": [{"quantity": 1, "price": 10000, "assortment": p_ref}],
            },
        )
        assert r_dem.status_code == 200
        # List WITHOUT expand=positions -> MetaArray has meta + size, NO rows!
        r_list = await client.get("/api/remap/1.2/entity/demand", headers=headers)
        assert r_list.status_code == 200
        assert r_list.headers.get("content-encoding") == "gzip"
        row0 = r_list.json()["rows"][0]
        assert "rows" not in row0["positions"]
        assert row0["positions"]["meta"]["size"] == 1
        # List WITH expand=positions -> rows included!
        r_list_exp = await client.get(
            "/api/remap/1.2/entity/demand",
            params={"expand": "positions"},
            headers=headers,
        )
        assert r_list_exp.status_code == 200
        assert len(r_list_exp.json()["rows"][0]["positions"]["rows"]) == 1
