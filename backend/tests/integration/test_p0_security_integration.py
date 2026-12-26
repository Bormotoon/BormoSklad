"""Integration tests for PHASE P0 security requirements against PostgreSQL 18."""

from __future__ import annotations

import base64
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.config import get_settings
from bormosklad.core.db import create_db_pool
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    OrganizationCreate,
    WarehouseCreate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_organization,
    create_warehouse,
)
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.iam.rbac import EmployeeCreate, RoleCreate, create_employee, create_role
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.services.posting import create_document
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_p0_security_end_to_end(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    app = create_app()
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    slug = f"p0sec-{uuid7().hex[-10:]}"
    tenant_id = None

    async with pool:
        app.state.db_pool = pool
        tenant = await create_tenant(pool, TenantCreate(slug=slug, name="P0 Security Tenant"))
        tenant_id = tenant.id

        try:
            org = await create_organization(pool, tenant_id, OrganizationCreate(name="P0 Org"))
            wh1 = await create_warehouse(pool, tenant_id, WarehouseCreate(name="WH Allowed"))
            wh2 = await create_warehouse(pool, tenant_id, WarehouseCreate(name="WH Forbidden"))
            sku = await create_assortment(
                pool,
                tenant_id,
                AssortmentCreate(
                    name="Secret Cost SKU",
                    code=f"P0-{uuid7().hex[-6:]}",
                    buy_price_minor=MinorMoney(1234500),
                ),
            )
            await create_document(
                pool,
                tenant_id,
                DocumentCreate(
                    doc_type="supply",
                    doc_number="SUP-P0-1",
                    organization_id=org.id,
                    warehouse_id=wh1.id,
                    applicable=True,
                    positions=[
                        DocumentLineCreate(
                            assortment_id=sku.id,
                            quantity=Qty(Decimal("2")),
                            price_minor=MinorMoney(1234500),
                        )
                    ],
                ),
            )

            cashier_role = await create_role(
                pool,
                tenant_id,
                RoleCreate(name="Cashier", can_view_cost=False, permissions={"scopes": ["*"]}),
            )
            emp = await create_employee(
                pool,
                tenant_id,
                EmployeeCreate(
                    name="Restricted Cashier",
                    login="cashier",
                    role_id=cashier_role.id,
                    allowed_warehouse_ids=[wh1.id],
                    can_view_cost=False,
                    password="correct-password",
                ),
            )

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                # P0-01: X-Tenant-Id without Bearer -> 401
                r_bypass = await client.get(
                    "/api/v2/catalog/warehouses",
                    headers={"X-Tenant-Id": str(tenant_id)},
                )
                assert r_bypass.status_code == 401

                # P0-02: Basic Auth wrong password -> 401; right password -> 200
                bad_basic = base64.b64encode(f"cashier@{slug}:wrong-password".encode()).decode()
                r_bad = await client.post(
                    "/api/remap/1.2/security/token",
                    headers={"Authorization": f"Basic {bad_basic}"},
                )
                assert r_bad.status_code == 401

                good_basic = base64.b64encode(f"cashier@{slug}:correct-password".encode()).decode()
                r_tok1 = await client.post(
                    "/api/remap/1.2/security/token?strict_revoke=true",
                    headers={"Authorization": f"Basic {good_basic}"},
                )
                assert r_tok1.status_code == 200
                tok1 = r_tok1.json()["access_token"]

                # P0-03: strict_revoke=true revokes tok1 in PostgreSQL
                r_tok2 = await client.post(
                    "/api/remap/1.2/security/token?strict_revoke=true",
                    headers={"Authorization": f"Basic {good_basic}"},
                )
                assert r_tok2.status_code == 200
                tok2 = r_tok2.json()["access_token"]
                assert tok1 != tok2

                r_revoked = await client.get(
                    "/api/remap/1.2/entity/store",
                    headers={"Authorization": f"Bearer {tok1}"},
                )
                assert r_revoked.status_code == 401

                r_active = await client.get(
                    "/api/remap/1.2/entity/store",
                    headers={"Authorization": f"Bearer {tok2}"},
                )
                assert r_active.status_code == 200

                # P0-02: anonymous /api/v2/iam/tokens -> 401; admin key -> 200
                r_anon_tok = await client.post(
                    "/api/v2/iam/tokens",
                    json={"tenant_id": str(tenant_id)},
                )
                assert r_anon_tok.status_code == 401

                r_adm_tok = await client.post(
                    "/api/v2/iam/tokens",
                    json={"tenant_id": str(tenant_id), "can_view_cost": True},
                    headers={"X-Admin-Key": get_settings().admin_api_key},
                )
                assert r_adm_tok.status_code == 200

                # P0-04: can_view_cost=False masking & ABAC warehouse restriction
                restricted_tok = issue_scoped_token(
                    tenant_id=tenant_id,
                    actor_id=emp.id,
                    can_view_cost=False,
                    scopes=("*",),
                )
                r_headers = {"Authorization": f"Bearer {restricted_tok}"}

                assort_r = await client.get("/api/v2/catalog/assortment", headers=r_headers)
                assert assort_r.status_code == 200
                for item in assort_r.json()["items"]:
                    assert "buy_price_minor" not in item

                docs_r = await client.get("/api/v2/documents", headers=r_headers)
                assert docs_r.status_code == 200
                doc_id = docs_r.json()["items"][0]["id"]
                doc_detail = await client.get(f"/api/v2/documents/{doc_id}", headers=r_headers)
                assert doc_detail.status_code == 200
                for pos in doc_detail.json()["positions"]:
                    assert "computed_cost_minor" not in pos

                bal_r = await client.get("/api/v2/inventory/balances", headers=r_headers)
                assert bal_r.status_code == 200
                for b in bal_r.json():
                    assert "total_cost_minor" not in b

                led_r = await client.get("/api/v2/inventory/ledger", headers=r_headers)
                assert led_r.status_code == 200
                for entry in led_r.json()["items"]:
                    assert "computed_cost_minor" not in entry
                    assert "inward_unit_cost_minor" not in entry

                # ABAC forbidden warehouse -> 403
                forbidden_bal = await client.get(
                    f"/api/v2/inventory/balances?warehouse_id={wh2.id}",
                    headers=r_headers,
                )
                assert forbidden_bal.status_code == 403
        finally:
            async with admin_pool.connection() as conn, conn.transaction():
                await conn.execute(
                    "DELETE FROM active_remap_tokens WHERE tenant_id = %s", (tenant_id,)
                )
                await conn.execute("DELETE FROM revoked_tokens WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant_id,))
                await conn.execute(
                    "DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant_id,)
                )
                await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant_id,))
                await conn.execute(
                    "DELETE FROM stock_sync_state WHERE tenant_id = %s", (tenant_id,)
                )
                await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM employees WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM roles WHERE tenant_id = %s", (tenant_id,))
                await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))


@pytest.mark.integration
async def test_f1_01_rls_nullif_and_cross_tenant_token_isolation(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """Verify 0007_audit_round2_fixes.sql: NULLIF RLS without 22P02 and composite PK isolation."""
    from datetime import UTC, datetime, timedelta

    from bormosklad.api.auth import rotate_active_remap_token
    from bormosklad.core.db import tenant_tx

    app_pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=2)
    await app_pool.open()
    t1 = await create_tenant(
        admin_pool, TenantCreate(name="F1-01 T1", slug=f"f1-01-t1-{uuid7().hex[:8]}")
    )
    t2 = await create_tenant(
        admin_pool, TenantCreate(name="F1-01 T2", slug=f"f1-01-t2-{uuid7().hex[:8]}")
    )

    try:
        # 1. Without SET LOCAL app.tenant_id, SELECT COUNT(*) must return 0 (no 22P02 crash).
        async with app_pool.connection() as conn:
            c1 = await (await conn.execute("SELECT COUNT(*) FROM revoked_tokens")).fetchone()
            c2 = await (await conn.execute("SELECT COUNT(*) FROM active_remap_tokens")).fetchone()
            assert c1 is not None
            assert int(c1[0]) == 0
            assert c2 is not None
            assert int(c2[0]) == 0

        # 2. Same subject_key in two tenants must not collide or leak across tenants.
        exp = datetime.now(UTC) + timedelta(hours=1)
        await rotate_active_remap_token(app_pool, t1.id, "shared-login@example.com", "jti-t1", exp)
        await rotate_active_remap_token(app_pool, t2.id, "shared-login@example.com", "jti-t2", exp)

        async with tenant_tx(app_pool, t1.id) as conn:
            rows_t1 = await (await conn.execute("SELECT jti FROM active_remap_tokens")).fetchall()
            assert [r[0] for r in rows_t1] == ["jti-t1"]

        async with tenant_tx(app_pool, t2.id) as conn:
            rows_t2 = await (await conn.execute("SELECT jti FROM active_remap_tokens")).fetchall()
            assert [r[0] for r in rows_t2] == ["jti-t2"]
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM active_remap_tokens WHERE tenant_id = ANY(%s)", ([t1.id, t2.id],)
            )
            await conn.execute(
                "DELETE FROM revoked_tokens WHERE tenant_id = ANY(%s)", ([t1.id, t2.id],)
            )
            await conn.execute("DELETE FROM tenants WHERE id = ANY(%s)", ([t1.id, t2.id],))
        await app_pool.close()


@pytest.mark.integration
async def test_f1_02_rbac_abac_oracle_and_remap_errors(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """Verify F1-02: warehouse hijack, shared=False filter, limited login, 401, Remap errors."""
    from datetime import UTC, datetime, timedelta

    from bormosklad.modules.iam.rbac import set_closed_period
    from bormosklad.modules.iam.schemas import DepartmentCreate
    from bormosklad.modules.iam.service import create_department

    app = create_app()
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    await pool.open()
    app.state.db_pool = pool

    tenant = await create_tenant(
        admin_pool,
        TenantCreate(
            name="F1-02 Tenant",
            slug=f"f1-02-{uuid7().hex[:8]}",
            stock_policy="STRICT_BLOCK",
        ),
    )
    tenant_id = tenant.id
    try:
        dept1 = await create_department(pool, tenant_id, DepartmentCreate(name="Dept 1"))
        dept2 = await create_department(pool, tenant_id, DepartmentCreate(name="Dept 2"))
        org = await create_organization(pool, tenant_id, OrganizationCreate(name="Org F1-02"))
        wh1 = await create_warehouse(pool, tenant_id, WarehouseCreate(name="WH1"))
        wh2 = await create_warehouse(pool, tenant_id, WarehouseCreate(name="WH2"))
        item = await create_assortment(
            pool,
            tenant_id,
            AssortmentCreate(name="Item F1-02", kind="product", buy_price_minor=MinorMoney(10000)),
        )
        # Create restricted employee in dept1, allowed only wh1, limited scopes, can_view_cost=False
        emp = await create_employee(
            pool,
            tenant_id,
            EmployeeCreate(
                login="limited_f102",
                password="Secret123!",
                name="Limited User",
                department_id=dept1.id,
                allowed_warehouse_ids=[wh1.id],
                can_view_cost=False,
            ),
        )
        # Assign role with docs:read, docs:write
        async with admin_pool.connection() as conn, conn.transaction():
            role_id = uuid7()
            await conn.execute(
                """
                INSERT INTO roles (id, tenant_id, name, permissions)
                VALUES (%s, %s, %s, %s::jsonb)
                """,
                (
                    role_id,
                    tenant_id,
                    "limited_role",
                    '{"scopes": ["docs:read", "docs:write"]}',
                ),
            )
            await conn.execute(
                "UPDATE employees SET role_id = %s WHERE id = %s",
                (role_id, emp.id),
            )

        # Doc on wh2 (not allowed for emp)
        doc_wh2 = await create_document(
            pool,
            tenant_id,
            DocumentCreate(
                doc_type="customerorder",
                doc_number="ORD-WH2",
                applicable=False,
                organization_id=org.id,
                warehouse_id=wh2.id,
                positions=[],
            ),
        )
        # Non-shared doc in dept2 on wh1 (should be hidden from emp in dept1)
        doc_dept2_private = await create_document(
            pool,
            tenant_id,
            DocumentCreate(
                doc_type="customerorder",
                doc_number="ORD-DEPT2-PRIV",
                applicable=False,
                organization_id=org.id,
                warehouse_id=wh1.id,
                department_id=dept2.id,
                shared=False,
                positions=[],
            ),
        )

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # (d) 401 (not 404) for anonymous token request with non-existent tenant
            r_oracle = await client.post(
                "/api/v2/iam/tokens",
                json={"tenant_id": str(uuid7()), "login": "nobody", "password": "x"},
            )
            assert r_oracle.status_code == 401

            # (c) login+password without explicit scopes/can_view_cost uses employee defaults
            r_login = await client.post(
                "/api/v2/iam/tokens",
                json={
                    "tenant_id": str(tenant_id),
                    "login": "limited_f102",
                    "password": "Secret123!",
                },
            )
            assert r_login.status_code == 200, r_login.text
            emp_token = r_login.json()["access_token"]
            emp_headers = {"Authorization": f"Bearer {emp_token}"}

            # (a) PUT hijack attempt on doc_wh2 changing warehouse_id to wh1 must return 403
            r_hijack = await client.put(
                f"/api/v2/documents/{doc_wh2.id}",
                headers=emp_headers,
                json={"warehouse_id": str(wh1.id)},
            )
            assert r_hijack.status_code == 403

            # (b) shared=False doc in dept2 must be hidden from list
            r_list = await client.get("/api/v2/documents", headers=emp_headers)
            assert r_list.status_code == 200
            listed_ids = {it["id"] for it in r_list.json()["items"]}
            assert str(doc_dept2_private.id) not in listed_ids

            # (e) Remap 1.2 InsufficientStockError / ClosedPeriodError returns {"errors": [...]}
            admin_token = issue_scoped_token(
                tenant_id=tenant_id, actor_id=None, can_view_cost=True, scopes=("*",)
            )
            admin_headers = {"Authorization": f"Bearer {admin_token}"}
            base_url = get_settings().base_url
            r_insuff = await client.post(
                "/api/remap/1.2/entity/demand",
                headers=admin_headers,
                json={
                    "name": "DEM-INSUFF",
                    "applicable": True,
                    "organization": {
                        "meta": {
                            "href": f"{base_url}/entity/organization/{org.id}",
                            "type": "organization",
                        }
                    },
                    "store": {
                        "meta": {"href": f"{base_url}/entity/store/{wh1.id}", "type": "store"}
                    },
                    "positions": [
                        {
                            "assortment": {
                                "meta": {
                                    "href": f"{base_url}/entity/product/{item.id}",
                                    "type": "product",
                                }
                            },
                            "quantity": 10,
                            "price": 1000,
                        }
                    ],
                },
            )
            assert r_insuff.status_code == 409
            assert "errors" in r_insuff.json()

            await set_closed_period(
                admin_pool, tenant_id, "demand", datetime.now(UTC) + timedelta(days=1)
            )
            r_closed = await client.post(
                "/api/remap/1.2/entity/demand",
                headers=admin_headers,
                json={
                    "name": "DEM-CLOSED",
                    "applicable": True,
                    "organization": {
                        "meta": {
                            "href": f"{base_url}/entity/organization/{org.id}",
                            "type": "organization",
                        }
                    },
                    "store": {
                        "meta": {"href": f"{base_url}/entity/store/{wh1.id}", "type": "store"}
                    },
                    "positions": [],
                },
            )
            assert r_closed.status_code == 409
            assert "errors" in r_closed.json()
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM employees WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM roles WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM departments WHERE tenant_id = %s", (tenant_id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))
        await pool.close()


@pytest.mark.integration
async def test_t3_4_distributed_rate_limiter_and_cleanup(
    app_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """Two independent TokenRateLimiter instances share limits via PostgreSQL rate_limit_buckets."""
    from bormosklad.api.remap12.ratelimit import TokenRateLimiter

    key = f"t34-test-{uuid7().hex[-8:]}"
    limiter_a = TokenRateLimiter(limit=3, window_ms=60_000)
    limiter_b = TokenRateLimiter(limit=3, window_ms=60_000)

    assert (await limiter_a.check_db(app_pool, key)).allowed is True
    assert (await limiter_b.check_db(app_pool, key)).allowed is True
    assert (await limiter_a.check_db(app_pool, key)).allowed is True
    d4 = await limiter_b.check_db(app_pool, key)
    assert d4.allowed is False
    assert d4.remaining == 0

    # Expired bucket cleanup works under bormosklad_app
    exp_key = f"t34-exp-{uuid7().hex[-8:]}"
    async with app_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO rate_limit_buckets (bucket_key, window_start_ms, req_count, expires_at) "
            "VALUES (%s, 1, 5, NOW() - INTERVAL '1 minute')",
            (exp_key,),
        )
        res = await conn.execute("DELETE FROM rate_limit_buckets WHERE expires_at <= NOW()")
        assert res.rowcount >= 1
        await conn.execute("DELETE FROM rate_limit_buckets WHERE bucket_key = %s", (key,))


@pytest.mark.integration
async def test_f3_finance_closed_period_max_and_opex_tombstone(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    from datetime import UTC, datetime

    from bormosklad.core.db import tenant_tx
    from bormosklad.core.errors import ClosedPeriodError
    from bormosklad.core.money import MinorMoney
    from bormosklad.modules.finance.schemas import PaymentCreate, PaymentUpdate
    from bormosklad.modules.finance.service import (
        _check_finance_closed_period,  # pyright: ignore[reportPrivateUsage]
        create_payment,
        update_payment,
    )

    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="F3 Finance Corp", slug=f"f3-fin-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id
    # Specific doc_type is earlier (2025-01-01) than wildcard '*' (2025-06-01):
    # max(candidates) MUST block 2025-03-01!
    async with admin_pool.connection() as conn:
        await conn.execute(
            """
            UPDATE tenants
            SET closed_periods = jsonb_build_object(
                'paymentout', '2025-01-01T00:00:00+00:00',
                '*', '2025-06-01T00:00:00+00:00'
            )
            WHERE id = %s
            """,
            (t_id,),
        )
    async with tenant_tx(app_pool, t_id) as conn:
        with pytest.raises(ClosedPeriodError):
            await _check_finance_closed_period(
                conn, t_id, "paymentout", datetime(2025, 3, 1, tzinfo=UTC)
            )
    async with admin_pool.connection() as conn:
        await conn.execute("UPDATE tenants SET closed_periods = '{}'::jsonb WHERE id = %s", (t_id,))

    # Bridge OPEX tombstone enqueued when switching article include_in_mp_pnl TRUE -> FALSE
    org_id = uuid7()
    art_inc = uuid7()
    art_exc = uuid7()
    conn_id = uuid7()
    async with tenant_tx(app_pool, t_id) as conn:
        await conn.execute(
            "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, 'F3 Org')",
            (org_id, t_id),
        )
        await conn.execute(
            "INSERT INTO payment_articles (id, tenant_id, name, kind, include_in_mp_pnl) "
            "VALUES (%s, %s, 'Ads', 'EXPENSE', TRUE), (%s, %s, 'NonMP', 'EXPENSE', FALSE)",
            (art_inc, t_id, art_exc, t_id),
        )
        await conn.execute(
            "INSERT INTO bridge_connections "
            "(id, tenant_id, peer_product, peer_base_url, peer_organization_id, "
            "local_token_jti, status) "
            "VALUES (%s, %s, 'bormostats', 'https://bs.example.com', 'org-1', 'jti-f3', 'ACTIVE')",
            (conn_id, t_id),
        )
    pay = await create_payment(
        app_pool,
        t_id,
        PaymentCreate(
            doc_type="paymentout",
            doc_number="PO-F3",
            organization_id=org_id,
            article_id=art_inc,
            amount_minor=MinorMoney(50000),
            applicable=True,
        ),
    )
    # Clear existing queued tasks so we strictly verify update_payment enqueues the tombstone
    async with admin_pool.connection() as conn:
        await conn.execute(
            "DELETE FROM procrastinate_jobs WHERE args->>'tenant_id' = %s",
            (str(t_id),),
        )
    updated = await update_payment(
        app_pool,
        t_id,
        pay.id,
        PaymentUpdate(article_id=art_exc),
    )
    assert updated is not None
    async with admin_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM procrastinate_jobs "
            "WHERE task_name = 'integrations.bridge_push_opex' AND args->>'tenant_id' = %s",
            (str(t_id),),
        )
        row = await cur.fetchone()
        assert row is not None
        assert int(row[0]) >= 1


@pytest.mark.integration
async def test_f3_sse_stateless_ticket_file_isolation_and_owner_expand(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
    tmp_path: object,
) -> None:
    import base64
    from decimal import Decimal
    from pathlib import Path

    import httpx

    from bormosklad.api.remap12.dataloader import batch_expand_entities
    from bormosklad.core.config import reset_settings_cache
    from bormosklad.core.db import tenant_tx
    from bormosklad.core.events import EventBroadcaster
    from bormosklad.core.money import MinorMoney, Qty
    from bormosklad.modules.catalog.files_service import EntityFileCreate, save_entity_file
    from bormosklad.modules.catalog.schemas import AssortmentCreate
    from bormosklad.modules.catalog.service import create_assortment
    from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
    from bormosklad.modules.iam.rbac import EmployeeCreate, create_employee
    from bormosklad.services.posting import create_document

    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="F3 Security Corp", slug=f"f3-sec-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id

    # 1. Stateless HMAC SSE ticket works across two separate EventBroadcaster instances
    #    (simulating Granian --workers 2 / K8s pods) and rejects replay.
    worker_a = EventBroadcaster()
    worker_b = EventBroadcaster()
    ticket = worker_a.issue_ticket(t_id, ttl_seconds=60)
    assert await worker_b.consume_ticket_db(app_pool, ticket) == str(t_id)
    assert await worker_b.consume_ticket_db(app_pool, ticket) is None  # replay rejected

    # 2. Revoked Bearer token rejected on POST /api/v2/iam/tokens
    tok_issuer = issue_scoped_token(tenant_id=t_id, scopes=("iam:tokens:issue",))
    app = create_app()
    app.state.db_pool = app_pool
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        r_rev = await client.post(
            "/api/v2/iam/tokens/revoke",
            headers={"Authorization": f"Bearer {tok_issuer}"},
        )
        assert r_rev.status_code == 204
        r_reissue = await client.post(
            "/api/v2/iam/tokens",
            headers={"Authorization": f"Bearer {tok_issuer}"},
            json={"tenant_id": str(t_id), "scopes": ["iam:tokens:issue"]},
        )
        assert r_reissue.status_code == 401

        # 3. SSE stream bypasses GZipMiddleware
        tok_all = issue_scoped_token(tenant_id=t_id, scopes=("*",))
        r_sse = await client.get(
            "/api/v2/events/stream",
            params={"ticket": worker_a.issue_ticket(t_id, ttl_seconds=60), "max_events": 1},
            headers={"Accept-Encoding": "gzip"},
        )
        assert r_sse.status_code == 200
        assert r_sse.headers.get("content-encoding") == "identity"

        # 4. File download isolation: catalog:read CANNOT download document file
        wh_id = uuid7()
        org_id = uuid7()
        cp_id = uuid7()
        async with tenant_tx(app_pool, t_id) as conn:
            await conn.execute(
                "INSERT INTO warehouses (id, tenant_id, name) VALUES (%s, %s, 'F3 WH')",
                (wh_id, t_id),
            )
            await conn.execute(
                "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, 'F3 Org')",
                (org_id, t_id),
            )
            await conn.execute(
                "INSERT INTO counterparties (id, tenant_id, name) VALUES (%s, %s, 'F3 CP')",
                (cp_id, t_id),
            )
        svc = await create_assortment(
            app_pool, t_id, AssortmentCreate(name="F3 Service", kind="service")
        )
        doc = await create_document(
            app_pool,
            t_id,
            DocumentCreate(
                doc_type="demand",
                doc_number="DEM-F3-SVC",
                organization_id=org_id,
                warehouse_id=wh_id,
                counterparty_id=cp_id,
                applicable=True,
                positions=[
                    DocumentLineCreate(
                        assortment_id=svc.id,
                        quantity=Qty(Decimal("1")),
                        price_minor=MinorMoney(250000),
                    )
                ],
            ),
        )
        # Verify service-only demand updated counterparty_balances!
        async with tenant_tx(app_pool, t_id) as conn:
            cur_cb = await conn.execute(
                "SELECT balance_minor FROM counterparty_balances "
                "WHERE tenant_id = %s AND counterparty_id = %s",
                (t_id, cp_id),
            )
            cb_row = await cur_cb.fetchone()
            assert cb_row is not None
            assert int(cb_row[0]) == 250000

        doc_file = await save_entity_file(
            app_pool,
            t_id,
            entity_type="document",
            entity_id=doc.id,
            payload=EntityFileCreate(
                filename="secret.txt",
                content_type="text/plain",
                content_b64=base64.b64encode(b"top-secret").decode("ascii"),
            ),
        )
        tok_cat = issue_scoped_token(tenant_id=t_id, scopes=("catalog:read",))
        tok_doc = issue_scoped_token(tenant_id=t_id, scopes=("docs:read",))
        r_leak = await client.get(
            f"/api/v2/catalog/files/{doc_file.id}/download",
            headers={"Authorization": f"Bearer {tok_cat}"},
        )
        assert r_leak.status_code == 404
        r_ok = await client.get(
            f"/api/v2/documents/files/{doc_file.id}/download",
            headers={"Authorization": f"Bearer {tok_doc}"},
        )
        assert r_ok.status_code == 200
        assert r_ok.content == b"top-secret"

        # 5. Remap 1.2 rate limiter persists bucket in PG rate_limit_buckets
        r_rm = await client.get(
            "/api/remap/1.2/entity/product",
            headers={"Authorization": f"Bearer {tok_all}"},
        )
        assert r_rm.status_code == 200
        async with app_pool.connection() as conn:
            cur_rl = await conn.execute(
                "SELECT count(*) FROM rate_limit_buckets WHERE bucket_key LIKE 'api:%'"
            )
            rl_row = await cur_rl.fetchone()
            assert rl_row is not None
            assert int(rl_row[0]) >= 1

    # 6. expand=owner NEVER leaks password_hash
    emp = await create_employee(
        app_pool,
        t_id,
        EmployeeCreate(
            name="Alice F3",
            login=f"alice-{uuid7().hex[-6:]}",
            email="alice@example.com",
            password="SuperSecretPassword123!",
        ),
    )
    async with tenant_tx(app_pool, t_id) as conn:
        rows = [
            {
                "owner": {
                    "meta": {
                        "href": f"http://testserver/api/remap/1.2/entity/employee/{emp.id}",
                        "type": "employee",
                    }
                }
            }
        ]
        expanded = await batch_expand_entities(
            conn,
            tenant_id=t_id,
            base_url="http://testserver",
            rows=rows,
            expand_param="owner",
            limit=10,
            scopes=("*",),
        )
    owner_obj = expanded[0]["owner"]
    assert owner_obj["name"] == "Alice F3"
    assert "password_hash" not in owner_obj

    # 7. Orphan blob cleanup on DB failure
    assert isinstance(tmp_path, Path)
    import os
    from unittest.mock import AsyncMock, patch

    os.environ["BORMOSKLAD_BLOB_DIR"] = str(tmp_path / "blobs")
    reset_settings_cache()
    try:
        with (
            patch(
                "bormosklad.modules.catalog.files_service.fetch_one_sa",
                new=AsyncMock(side_effect=RuntimeError("simulated DB failure")),
            ),
            pytest.raises(RuntimeError, match="simulated DB failure"),
        ):
            await save_entity_file(
                app_pool,
                t_id,
                entity_type="product",
                entity_id=uuid7(),
                payload=EntityFileCreate(
                    filename="orphan.bin",
                    content_type="application/octet-stream",
                    content_b64=base64.b64encode(b"orphan-data").decode("ascii"),
                ),
            )
        blob_root = tmp_path / "blobs"
        remaining_files = (
            [p for p in blob_root.rglob("*") if p.is_file()] if blob_root.exists() else []
        )
        assert remaining_files == []
    finally:
        os.environ.pop("BORMOSKLAD_BLOB_DIR", None)
        reset_settings_cache()
