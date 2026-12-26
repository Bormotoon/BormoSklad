"""Real E2E smoke test against FastAPI + PG18 + real built `frontend/dist` (zero API mocks)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest

from bormosklad.api.app import create_app
from bormosklad.core.config import reset_settings_cache
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.iam.rbac import EmployeeCreate, RoleCreate, create_employee, create_role
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"


@pytest.mark.integration
async def test_f11_e2e_smoke_spa_live_api_pg18_and_pdf(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (FRONTEND_DIST / "index.html").is_file(), (
        "frontend/dist/index.html missing — run `cd frontend && npm run build` first"
    )
    monkeypatch.setenv("BORMOSKLAD_STATIC_DIR", str(FRONTEND_DIST))
    reset_settings_cache()

    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="E2E Smoke Corp", slug=f"e2e-{uuid7().hex[-8:]}"),
    )
    role = await create_role(
        app_pool,
        tenant.id,
        RoleCreate(name="Admin", can_view_cost=True, permissions={"scopes": ["*"]}),
    )
    login_name = f"e2e-admin-{uuid7().hex[-6:]}"
    password = "E2eStrongPassword123!"
    await create_employee(
        app_pool,
        tenant.id,
        EmployeeCreate(
            name="E2E Admin",
            login=login_name,
            role_id=role.id,
            can_view_cost=True,
            password=password,
        ),
    )

    app = create_app()
    app.state.db_pool = app_pool
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            # 1. Load real built Vite SPA at `/`
            r_spa = await client.get("/")
            assert r_spa.status_code == 200
            assert "<!doctype html>" in r_spa.text.lower()
            assert "/assets/" in r_spa.text

            # 2. Authenticate via /api/v2/iam/tokens
            r_tok = await client.post(
                "/api/v2/iam/tokens",
                json={"tenant_id": str(tenant.id), "login": login_name, "password": password},
            )
            assert r_tok.status_code == 200, r_tok.text
            token = r_tok.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            # 3. Create organization, warehouse, and product
            r_org = await client.post(
                "/api/v2/catalog/organizations",
                headers=headers,
                json={"name": "ООО Смоук"},
            )
            assert r_org.status_code == 201, r_org.text
            org_id = r_org.json()["id"]

            r_wh = await client.post(
                "/api/v2/catalog/warehouses",
                headers=headers,
                json={"name": "Основной склад"},
            )
            assert r_wh.status_code == 201, r_wh.text
            wh_id = r_wh.json()["id"]

            r_prod = await client.post(
                "/api/v2/catalog/assortment",
                headers=headers,
                json={"name": "Смоук Товар", "kind": "product"},
            )
            assert r_prod.status_code == 201, r_prod.text
            prod_id = r_prod.json()["id"]

            # 4. Post supply document
            r_sup = await client.post(
                "/api/v2/documents",
                headers=headers,
                json={
                    "doc_type": "supply",
                    "doc_number": "SUP-E2E-1",
                    "organization_id": org_id,
                    "warehouse_id": wh_id,
                    "applicable": True,
                    "positions": [
                        {
                            "assortment_id": prod_id,
                            "quantity": "7.000000",
                            "price_minor": 1500000,
                        }
                    ],
                },
            )
            assert r_sup.status_code == 201, r_sup.text
            doc_id = r_sup.json()["id"]

            # 5. Verify balance in /api/v2/inventory/balances
            r_bal = await client.get(
                "/api/v2/inventory/balances",
                params={"warehouse_id": wh_id},
                headers=headers,
            )
            assert r_bal.status_code == 200, r_bal.text
            matching = [b for b in r_bal.json() if b["assortment_id"] == prod_id]
            assert len(matching) == 1
            assert Decimal(str(matching[0]["stock_qty"])) == Decimal("7")

            # 6. Render real Typst PDF
            r_pdf = await client.get(
                f"/api/v2/documents/{doc_id}/print",
                params={"template": "upd"},
                headers=headers,
            )
            assert r_pdf.status_code == 200, r_pdf.text
            assert r_pdf.content.startswith(b"%PDF-")

            # 7. Verify all new /api/v2/reporting/* endpoints (profitability, turnover, settlements)
            for rep_path in (
                "/api/v2/reporting/profitability",
                "/api/v2/reporting/turnover",
                "/api/v2/reporting/settlements",
            ):
                r_rep = await client.get(rep_path, headers=headers)
                assert r_rep.status_code == 200, f"{rep_path}: {r_rep.text}"
                assert isinstance(r_rep.json(), list)

            # 8. Remap 1.2 bundle invariant: SERIAL component rejected via set_bundle_components
            r_ser = await client.post(
                "/api/v2/catalog/assortment",
                headers=headers,
                json={"name": "Serial Item", "kind": "product", "tracking_type": "SERIAL"},
            )
            assert r_ser.status_code == 201
            ser_id = r_ser.json()["id"]
            r_bnd = await client.post(
                "/api/v2/catalog/assortment",
                headers=headers,
                json={"name": "Bundle R2", "kind": "bundle"},
            )
            assert r_bnd.status_code == 201
            bnd_id = r_bnd.json()["id"]
            r_bad_bc = await client.post(
                f"/api/remap/1.2/entity/bundle/{bnd_id}/components",
                headers=headers,
                json={
                    "rows": [
                        {
                            "quantity": 1,
                            "assortment": {
                                "meta": {
                                    "href": f"http://testserver/api/remap/1.2/entity/product/{ser_id}",
                                    "type": "product",
                                }
                            },
                        }
                    ]
                },
            )
            assert r_bad_bc.status_code >= 400

            # 9. Remap 1.2 finance bulk POST + format_remap_dt + wrong doc_type PUT -> 404
            org_ref = {
                "meta": {
                    "href": f"http://testserver/api/remap/1.2/entity/organization/{org_id}",
                    "type": "organization",
                }
            }
            r_pout = await client.post(
                "/api/remap/1.2/entity/paymentout",
                headers=headers,
                json=[{"name": "PO-R2-1", "organization": org_ref, "sum": 10000}],
            )
            assert r_pout.status_code == 200, r_pout.text
            pout_raw = r_pout.json()
            assert isinstance(pout_raw, list)
            pout_list = cast("list[dict[str, Any]]", pout_raw)
            assert len(pout_list) == 1
            assert " " in str(pout_list[0]["moment"])
            assert "T" not in str(pout_list[0]["moment"])
            pout_id = str(pout_list[0]["id"])
            r_wrong_put = await client.put(
                f"/api/remap/1.2/entity/paymentin/{pout_id}",
                headers=headers,
                json={"name": "hijack"},
            )
            assert r_wrong_put.status_code == 404
    finally:
        reset_settings_cache()
