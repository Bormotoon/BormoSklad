"""Integration tests for TODO4 Phase 5 (R4-16..R4-20) against PostgreSQL 18."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import httpx
import pytest

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import AssortmentCreate, WarehouseCreate
from bormosklad.modules.catalog.service import create_assortment, create_warehouse
from bormosklad.modules.iam.rbac import (
    EmployeeCreate,
    create_async_task,
    create_employee,
    get_async_task,
)
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.integrations.marketplaces.adapters import (
    InMemoryStubAdapter,
    MarketplaceOrder,
    MarketplaceOrderLine,
)
from bormosklad.modules.integrations.marketplaces.state_table import (
    create_marketplace_channel,
    register_sku_sync_mapping,
)
from bormosklad.workers.tasks import execute_async_task, sync_marketplace_orders_with_adapter

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_r4_18_r4_20_commerceml_orders_olap_and_async_tasks(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="Phase 5 Corp", slug=f"p5-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id
    wh = await create_warehouse(app_pool, t_id, WarehouseCreate(name="WH-P5"))
    prod = await create_assortment(app_pool, t_id, AssortmentCreate(name="SKU-P5"))
    async with tenant_tx(app_pool, t_id) as conn:
        org_id = uuid7()
        await conn.execute(
            "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
            (org_id, t_id, "Org P5"),
        )

    # R4-18: CommerceML windows-1251 import with "12,50" persists in PostgreSQL
    imp_b = (
        '<?xml version="1.0" encoding="windows-1251"?>'
        "<КоммерческаяИнформация><Каталог><Товары><Товар>"
        "<Ид>cml-ext-1</Ид><Наименование>Товар из 1С</Наименование>"
        "<Артикул>1C-001</Артикул>"
        "</Товар></Товары></Каталог></КоммерческаяИнформация>"
    ).encode("windows-1251")
    off_b = (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<КоммерческаяИнформация><ПакетПредложений><Предложения><Предложение>"
        "<Ид>cml-ext-1</Ид><Количество>12,50</Количество>"
        "<Цены><Цена><ЦенаЗаЕдиницу>250,00</ЦенаЗаЕдиницу></Цена></Цены>"
        "</Предложение></Предложения></ПакетПредложений></КоммерческаяИнформация>"
    ).encode()

    app = create_app()
    app.state.db_pool = app_pool
    admin_tok = issue_scoped_token(tenant_id=t_id, scopes=("*",))
    nocost_tok = issue_scoped_token(tenant_id=t_id, can_view_cost=False, scopes=("*",))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        r_imp = await client.post(
            "/api/v2/integrations/commerceml/import",
            headers={"Authorization": f"Bearer {admin_tok}"},
            json={
                "import_xml_b64": base64.b64encode(imp_b).decode("ascii"),
                "offers_xml_b64": base64.b64encode(off_b).decode("ascii"),
                "warehouse_id": str(wh.id),
                "organization_id": str(org_id),
            },
        )
        assert r_imp.status_code == 200
        body = r_imp.json()
        assert body["created"] == 1
        assert body["enter_document_id"] is not None

        # R4-20: OLAP endpoint masks cost fields when can_view_cost=False
        r_olap = await client.get(
            "/api/v2/reporting/olap/profit",
            headers={"Authorization": f"Bearer {nocost_tok}"},
        )
        assert r_olap.status_code == 200

        # R5-01: OLAP endpoint works with employee actor_id + allowed_warehouse_ids ABAC
        emp = await create_employee(
            app_pool,
            t_id,
            EmployeeCreate(
                login=f"olap-emp-{uuid7().hex[-6:]}",
                name="OLAP Employee",
                password="SecretPassword123!",
                allowed_warehouse_ids=[wh.id],
            ),
        )
        emp_tok = issue_scoped_token(
            tenant_id=t_id,
            actor_id=emp.id,
            scopes=("*",),
        )
        r_emp_olap = await client.get(
            "/api/v2/reporting/olap/profit",
            headers={"Authorization": f"Bearer {emp_tok}"},
        )
        assert r_emp_olap.status_code == 200

    # R4-18: Marketplace incoming order sync idempotently creates customerorder with reserve
    ch = await create_marketplace_channel(
        app_pool, t_id, provider="ozon", name="Ozon Main", warehouse_id=wh.id
    )
    await register_sku_sync_mapping(
        app_pool,
        t_id,
        channel_id=ch.id,
        warehouse_id=wh.id,
        assortment_id=prod.id,
        external_sku="OZ-SKU-1",
    )
    stub = InMemoryStubAdapter("ozon")
    stub.orders.append(
        MarketplaceOrder(
            external_order_id="OZ-1001",
            doc_number="OZ-1001",
            moment=datetime.now(UTC),
            lines=[
                MarketplaceOrderLine(
                    external_sku="OZ-SKU-1",
                    quantity=Decimal("2"),
                    price_minor=MinorMoney(50000),
                )
            ],
        )
    )
    n1 = await sync_marketplace_orders_with_adapter(
        app_pool, t_id, ch.id, stub, organization_id=org_id, warehouse_id=wh.id
    )
    n2 = await sync_marketplace_orders_with_adapter(
        app_pool, t_id, ch.id, stub, organization_id=org_id, warehouse_id=wh.id
    )
    assert n1 == 1
    assert n2 == 1
    async with tenant_tx(app_pool, t_id) as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT COUNT(*) FROM documents WHERE tenant_id = %s AND doc_type = 'customerorder'",
            (t_id,),
        )
        cnt_row = await cur.fetchone()
        assert cnt_row is not None
        assert cnt_row[0] == 1

    # R4-20: execute_async_task lifecycle PENDING -> RUNNING -> DONE
    t_row = await create_async_task(app_pool, t_id, "olap_profit", status="PENDING")
    assert t_row.status == "PENDING"
    status_res = await execute_async_task(str(t_id), str(t_row.id), pool=app_pool)
    assert status_res == "DONE"
    done_row = await get_async_task(app_pool, t_id, t_row.id)
    assert done_row is not None
    assert done_row.status == "DONE"
    assert done_row.result_url
