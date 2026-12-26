"""Real end-to-end migration test: MoySklad mock source -> FastAPI Remap 1.2 -> PG18."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.cli.migrate_moysklad import MoySkladMigrator
from bormosklad.core.db import tenant_tx
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant

if TYPE_CHECKING:
    from pathlib import Path

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_migrator_e2e_full_migration_resume_and_idempotency(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
    tmp_path: Path,
) -> None:
    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="Migrator E2E Corp", slug=f"mig-e2e-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id
    token = issue_scoped_token(tenant_id=t_id, scopes=("*",))

    src_base = "https://mock.moysklad.ru/api/remap/1.2"
    org_id = str(uuid7())
    wh1_id = str(uuid7())
    wh2_id = str(uuid7())
    folder_id = str(uuid7())
    cp_id = str(uuid7())
    contract_id = str(uuid7())
    project_id = str(uuid7())
    prod1_id = str(uuid7())
    prod2_id = str(uuid7())
    bundle_id = str(uuid7())
    order_id = str(uuid7())

    def _ref(etype: str, eid: str) -> dict[str, Any]:
        return {"meta": {"href": f"{src_base}/entity/{etype}/{eid}", "type": etype}}

    source_data: dict[str, list[dict[str, Any]]] = {
        "currency": [{"id": str(uuid7()), "name": "Рубль", "isoCode": "RUB", "rate": 1}],
        "organization": [{"id": org_id, "name": "ООО Миграция"}],
        "store": [
            {"id": wh1_id, "name": "Склад 1"},
            {"id": wh2_id, "name": "Склад 2"},
        ],
        "productfolder": [{"id": folder_id, "name": "Основная папка"}],
        "counterparty": [{"id": cp_id, "name": "ООО Покупатель", "inn": "7701234567"}],
        "contract": [
            {
                "id": contract_id,
                "name": "Договор №1",
                "ownAgent": _ref("organization", org_id),
                "agent": _ref("counterparty", cp_id),
            }
        ],
        "project": [{"id": project_id, "name": "Проект Альфа"}],
        "product": [
            {
                "id": prod1_id,
                "name": "Товар А",
                "code": "P-A",
                "article": "ART-A",
                "buyPrice": {"value": 10000},
                "salePrices": [{"value": 20000}],
            },
            {
                "id": prod2_id,
                "name": "Товар Б",
                "code": "P-B",
                "article": "ART-B",
                "buyPrice": {"value": 5000},
                "salePrices": [{"value": 12000}],
            },
        ],
        "variant": [],
        "service": [],
        "bundle": [
            {
                "id": bundle_id,
                "name": "Комплект А+Б",
                "code": "BND-1",
                "components": {
                    "rows": [
                        {"quantity": 2, "assortment": _ref("product", prod1_id)},
                        {"quantity": 1, "assortment": _ref("product", prod2_id)},
                    ]
                },
            }
        ],
        "customerorder": [
            {
                "id": order_id,
                "name": "ORD-001",
                "applicable": True,
                "organization": _ref("organization", org_id),
                "store": _ref("store", wh1_id),
                "agent": _ref("counterparty", cp_id),
                "positions": {
                    "rows": [
                        {"quantity": 1, "price": 20000, "assortment": _ref("product", prod1_id)}
                    ]
                },
            }
        ],
        "purchaseorder": [],
    }
    stock_bystore_rows = [
        {
            "storeId": wh1_id,
            "stock": 10,
            "price": 10000,
            "assortment": _ref("product", prod1_id),
        },
        {
            "storeId": wh2_id,
            "stock": 5,
            "price": 5000,
            "assortment": _ref("product", prod2_id),
        },
    ]

    def source_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/remap/1.2")
        if path == "/report/stock/bystore":
            return httpx.Response(200, json={"rows": stock_bystore_rows})
        if path.startswith("/entity/"):
            etype = path.removeprefix("/entity/").split("/")[0]
            rows = source_data.get(etype, [])
            return httpx.Response(200, json={"rows": rows, "meta": {"size": len(rows)}})
        return httpx.Response(404, json={"errors": [{"error": f"unhandled {path}"}]})

    app = create_app()
    app.state.db_pool = app_pool
    state_file = tmp_path / "mig_state.json"
    migrator = MoySkladMigrator(
        source_base_url=src_base,
        source_token="src-tok",
        target_base_url="http://testserver",
        target_token=token,
        bulk_size=50,
    )

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(source_handler)) as src_client,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as tgt_client,
    ):
        summary1 = await migrator.run_full_migration(
            state_file=state_file,
            source_client=src_client,
            target_client=tgt_client,
        )
        assert summary1["errors"] == [], f"migration errors: {summary1['errors']}"
        assert summary1["opening_enters"] == 2
        assert state_file.is_file()
        saved_state = json.loads(state_file.read_text(encoding="utf-8"))
        assert "opening_enter" in saved_state.get("completed_stages", [])
        assert "bundle" in saved_state.get("completed_stages", [])

        # Verify bundle components were migrated with rewritten UUIDs
        tgt_bundle_id = migrator.id_map[("bundle", bundle_id)]
        r_comp = await tgt_client.get(
            f"/api/remap/1.2/entity/bundle/{tgt_bundle_id}/components",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r_comp.status_code == 200
        comp_rows = r_comp.json()["rows"]
        assert len(comp_rows) == 2

        # Verify exact stock balances & costs on both warehouses in PG18
        async with tenant_tx(app_pool, t_id) as conn:
            cur_bal = await conn.execute(
                """
                SELECT w.name, sb.stock_qty, sb.total_cost_minor
                FROM stock_balances AS sb
                JOIN warehouses AS w ON w.tenant_id = sb.tenant_id AND w.id = sb.warehouse_id
                WHERE sb.tenant_id = %s
                ORDER BY w.name
                """,
                (t_id,),
            )
            bals = {r[0]: (Decimal(str(r[1])), int(r[2])) for r in await cur_bal.fetchall()}
            assert bals["Склад 1"] == (Decimal("10"), 10_000_000)  # 10 * 100.00 RUB
            assert bals["Склад 2"] == (Decimal("5"), 2_500_000)  # 5 * 50.00 RUB

        # Repeat run with same state_file MUST be idempotent (0 errors, 0 new opening enters)
        summary2 = await migrator.run_full_migration(
            state_file=state_file,
            source_client=src_client,
            target_client=tgt_client,
        )
        assert summary2["errors"] == []
        assert summary2["opening_enters"] == 0
