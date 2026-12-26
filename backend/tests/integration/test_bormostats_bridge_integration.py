"""PostgreSQL 18 integration tests for BormoStats Bridge (BormoBridge v1)."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from psycopg import sql

from bormosklad.api.app import create_app
from bormosklad.api.auth import issue_scoped_token
from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    BundleComponentInput,
    WarehouseCreate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_warehouse,
    set_bundle_components,
)
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.finance.schemas import PaymentArticleCreate, PaymentCreate
from bormosklad.modules.finance.service import create_payment, create_payment_article
from bormosklad.services.posting import create_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

pytestmark = pytest.mark.integration


async def _seed_tenant_org_cp(
    admin_pool: AsyncConnectionPool[AsyncConnection],
    slug: str,
) -> tuple[UUID, UUID, UUID]:
    t_id = uuid4()
    org_id = uuid4()
    cp_id = uuid4()
    async with admin_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO tenants (id, slug, name) VALUES (%s, %s, %s)",
            (t_id, slug, f"Bridge Tenant {slug}"),
        )
        await conn.execute(
            "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
            (org_id, t_id, f"Org {slug}"),
        )
        await conn.execute(
            """
            INSERT INTO counterparties (id, tenant_id, name, company_type, archived)
            VALUES (%s, %s, %s, 'legal', FALSE)
            """,
            (cp_id, t_id, f"Supplier {slug}"),
        )
    return t_id, org_id, cp_id


async def _cleanup_bridge_tenant(
    admin_pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> None:
    tables = (
        "procrastinate_jobs",
        "revoked_tokens",
        "bridge_sku_links",
        "bridge_connections",
        "finance_ledger",
        "payment_articles",
        "counterparty_balances",
        "stock_sync_state",
        "marketplace_channels",
        "stock_lot_slot_balances",
        "stock_balances",
        "monthly_cost_checkpoints",
        "fifo_cost_layers",
        "stock_ledger",
        "document_links",
        "document_lines",
        "documents",
        "bundle_components",
        "assortment",
        "warehouse_slots",
        "warehouses",
        "counterparties",
        "organizations",
    )
    async with admin_pool.connection() as conn, conn.transaction():
        for tbl in tables:
            if tbl == "procrastinate_jobs":
                await conn.execute(
                    "DELETE FROM procrastinate_jobs WHERE args->>'tenant_id' = %s",
                    (str(tenant_id),),
                )
            else:
                await conn.execute(
                    sql.SQL("DELETE FROM {} WHERE tenant_id = %s").format(sql.Identifier(tbl)),
                    (tenant_id,),
                )
        await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))


async def test_bridge_1click_link_fifo_replacement_cogs_and_bundle(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    t_id, org_id, cp_id = await _seed_tenant_org_cp(admin_pool, f"cogs-{uuid4().hex[:6]}")
    try:
        wh = await create_warehouse(app_pool, t_id, WarehouseCreate(name="Main WH", code="MAIN"))
        item = await create_assortment(
            app_pool,
            t_id,
            AssortmentCreate(
                kind="product",
                name="Widget Pro",
                article="OFFER-101",
                buy_price_minor=MinorMoney(400_0000),
            ),
        )
        bundle = await create_assortment(
            app_pool,
            t_id,
            AssortmentCreate(
                kind="bundle",
                name="Widget 2-Pack",
                article="BUNDLE-202",
                bundle_overhead_minor=MinorMoney(50_0000),
            ),
        )
        await set_bundle_components(
            app_pool,
            t_id,
            bundle.id,
            [BundleComponentInput(component_id=item.id, quantity=Qty(Decimal("2")))],
        )

        # Supply 1: 10 pcs @ 500 RUB
        await create_document(
            app_pool,
            t_id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-1",
                applicable=True,
                organization_id=org_id,
                counterparty_id=cp_id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=item.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(500_0000),
                    )
                ],
            ),
        )
        # Supply 2: 5 pcs @ 700 RUB + 500 RUB overhead => 800 RUB/pc
        await create_document(
            app_pool,
            t_id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-2",
                applicable=True,
                organization_id=org_id,
                counterparty_id=cp_id,
                warehouse_id=wh.id,
                overhead_minor=MinorMoney(500_0000),
                positions=[
                    DocumentLineCreate(
                        assortment_id=item.id,
                        quantity=Qty(Decimal("5")),
                        price_minor=MinorMoney(700_0000),
                    )
                ],
            ),
        )

        app = create_app()
        app.state.db_pool = app_pool
        admin_token = issue_scoped_token(tenant_id=t_id, can_view_cost=True, scopes=("*",))
        no_cost_token = issue_scoped_token(tenant_id=t_id, can_view_cost=False, scopes=("*",))

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            conn_resp = await client.post(
                "/api/v2/integrations/bridge/connect",
                headers={"Authorization": f"Bearer {admin_token}"},
                json={"peer_base_url": "http://bormostats:8001", "peer_organization_id": "org-1"},
            )
            assert conn_resp.status_code == 200
            conn_data = conn_resp.json()
            assert conn_data["connected"] is True
            assert conn_data["linked_skus_count"] >= 2

            cogs_resp = await client.get(
                "/api/v2/integrations/bridge/cogs",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert cogs_resp.status_code == 200
            by_offer = {row["offer_id"]: row for row in cogs_resp.json()}
            # (10 * 500 + 5 * 800) / 15 = 600.0000
            assert Decimal(by_offer["OFFER-101"]["cost_price_rub"]) == Decimal("600.0000")
            # Replacement = latest open FIFO layer = 800.0000
            assert Decimal(by_offer["OFFER-101"]["replacement_cost_rub"]) == Decimal("800.0000")
            # Bundle = 2 * 600 + 50 = 1250.0000 (replacement = 2 * 800 + 50 = 1650.0000)
            assert Decimal(by_offer["BUNDLE-202"]["cost_price_rub"]) == Decimal("1250.0000")
            assert Decimal(by_offer["BUNDLE-202"]["replacement_cost_rub"]) == Decimal("1650.0000")

            # Cost masking / 403 check
            denied = await client.get(
                "/api/v2/integrations/bridge/cogs",
                headers={"Authorization": f"Bearer {no_cost_token}"},
            )
            assert denied.status_code == 403
    finally:
        await _cleanup_bridge_tenant(admin_pool, t_id)


async def test_bridge_fbo_mirror_realization_opex_drafts_and_unlink(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    t_id, org_id, cp_id = await _seed_tenant_org_cp(admin_pool, f"flow-{uuid4().hex[:6]}")
    try:
        wh = await create_warehouse(app_pool, t_id, WarehouseCreate(name="Main WH", code="MAIN"))
        item = await create_assortment(
            app_pool,
            t_id,
            AssortmentCreate(
                kind="product",
                name="Coffee Beans",
                article="OFFER-101",
                buy_price_minor=MinorMoney(300_0000),
            ),
        )
        await create_document(
            app_pool,
            t_id,
            DocumentCreate(
                doc_type="supply",
                doc_number="SUP-10",
                applicable=True,
                organization_id=org_id,
                counterparty_id=cp_id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=item.id,
                        quantity=Qty(Decimal("20")),
                        price_minor=MinorMoney(300_0000),
                    )
                ],
            ),
        )

        # OPEX articles: one included, one excluded (COGS supplier payment)
        art_rent = await create_payment_article(
            app_pool,
            t_id,
            PaymentArticleCreate(name="Аренда офиса", kind="EXPENSE", include_in_mp_pnl=True),
        )
        art_cogs = await create_payment_article(
            app_pool,
            t_id,
            PaymentArticleCreate(
                name="Оплата поставщику за товар", kind="EXPENSE", include_in_mp_pnl=False
            ),
        )
        await create_payment(
            app_pool,
            t_id,
            PaymentCreate(
                doc_type="paymentout",
                doc_number="PAY-RENT",
                organization_id=org_id,
                article_id=art_rent.id,
                amount_minor=MinorMoney(15_000_0000),
                purpose="Аренда за ноябрь",
            ),
        )
        await create_payment(
            app_pool,
            t_id,
            PaymentCreate(
                doc_type="paymentout",
                doc_number="PAY-SUP",
                organization_id=org_id,
                counterparty_id=cp_id,
                article_id=art_cogs.id,
                amount_minor=MinorMoney(50_000_0000),
                purpose="Закупка товара",
            ),
        )

        app = create_app()
        app.state.db_pool = app_pool
        admin_token = issue_scoped_token(tenant_id=t_id, can_view_cost=True, scopes=("*",))

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            c_resp = await client.post(
                "/api/v2/integrations/bridge/connect",
                headers={"Authorization": f"Bearer {admin_token}"},
                json={"peer_base_url": "http://bormostats:8001"},
            )
            assert c_resp.status_code == 200
            bridge_token = c_resp.json()["bridge_token"]
            assert bridge_token

            # 1. FBO mirror stock
            fbo_resp = await client.post(
                "/api/v2/integrations/bridge/fbo-stocks",
                headers={"Authorization": f"Bearer {bridge_token}"},
                json=[
                    {
                        "marketplace": "wb",
                        "account_id": "acc-1",
                        "offer_id": "OFFER-101",
                        "stock_qty": "50",
                    }
                ],
            )
            assert fbo_resp.status_code == 200
            assert fbo_resp.json()["updated"] == 1

            async with tenant_tx(app_pool, t_id) as conn:
                cur = await conn.execute(
                    """
                    SELECT sb.stock_qty, w.is_fbo_mirror
                    FROM stock_balances AS sb
                    JOIN warehouses AS w ON w.id = sb.warehouse_id
                    WHERE sb.tenant_id = %s AND w.is_fbo_mirror IS TRUE
                    """,
                    (t_id,),
                )
                fbo_row = await cur.fetchone()
                assert fbo_row is not None
                assert Decimal(str(fbo_row[0])) == Decimal("50")
                assert fbo_row[1] is True

                cur_dirty = await conn.execute(
                    "SELECT COUNT(*) FROM stock_sync_state WHERE tenant_id = %s AND dirty IS TRUE",
                    (t_id,),
                )
                dirty_row = await cur_dirty.fetchone()
                assert dirty_row is not None
                assert dirty_row[0] == 0

            # 2. Idempotent realization report with qty_returned -> commissionreportin (net_qty = 3)
            real_payload = {
                "marketplace": "wb",
                "account_id": "acc-1",
                "period_key": "2026-11",
                "doc_date": "2026-11-30",
                "lines": [
                    {
                        "external_sku": "OFFER-101",
                        "qty_sold": "5",
                        "qty_returned": "2",
                        "gross_sales_minor": 3000_0000,
                        "commission_minor": 450_0000,
                        "logistics_minor": 150_0000,
                    }
                ],
            }
            r1 = await client.post(
                "/api/v2/integrations/bridge/realization-report",
                headers={"Authorization": f"Bearer {bridge_token}"},
                json=real_payload,
            )
            assert r1.status_code == 200
            assert r1.json()["status"] == "imported"

            async with tenant_tx(app_pool, t_id) as conn:
                cur_dl = await conn.execute(
                    "SELECT quantity FROM document_lines WHERE tenant_id = %s AND document_id = %s",
                    (t_id, UUID(r1.json()["document_id"])),
                )
                dl_row = await cur_dl.fetchone()
                assert dl_row is not None
                assert Decimal(str(dl_row[0])) == Decimal("3")

            r2 = await client.post(
                "/api/v2/integrations/bridge/realization-report",
                headers={"Authorization": f"Bearer {bridge_token}"},
                json=real_payload,
            )
            assert r2.status_code == 200
            assert r2.json()["status"] == "already_imported"
            assert r2.json()["document_id"] == r1.json()["document_id"]

            # 3. OPEX export (only Аренда офиса)
            opex_resp = await client.get(
                "/api/v2/integrations/bridge/opex",
                headers={"Authorization": f"Bearer {bridge_token}"},
            )
            assert opex_resp.status_code == 200
            opex_items = opex_resp.json()
            assert len(opex_items) == 1
            assert opex_items[0]["category"] == "Аренда офиса"
            assert Decimal(opex_items[0]["amount_rub"]) == Decimal("15000.00")

            # 4. ERP drafts (purchaseorder by assortment_id AND move by offer_id only)
            po_resp = await client.post(
                "/api/v2/integrations/bridge/erp-drafts",
                headers={"Authorization": f"Bearer {bridge_token}"},
                json={
                    "draft_type": "purchaseorder",
                    "counterparty_id": str(cp_id),
                    "lines": [
                        {
                            "assortment_id": str(item.id),
                            "quantity": "15",
                            "price_minor": 300_0000,
                        }
                    ],
                },
            )
            assert po_resp.status_code == 201
            assert po_resp.json()["applicable"] is False

            move_offer_resp = await client.post(
                "/api/v2/integrations/bridge/erp-drafts",
                headers={"Authorization": f"Bearer {bridge_token}"},
                json={
                    "draft_type": "move",
                    "target_wh_id": str(wh.id),
                    "lines": [
                        {
                            "offer_id": "OFFER-101",
                            "quantity": "5",
                        }
                    ],
                },
            )
            assert move_offer_resp.status_code == 201
            assert move_offer_resp.json()["draft_type"] == "move"
            assert move_offer_resp.json()["applicable"] is False

            # 5. 1-Click Unlink -> revokes bridge_token, preserves all data
            disc = await client.post(
                "/api/v2/integrations/bridge/disconnect",
                headers={"Authorization": f"Bearer {admin_token}"},
            )
            assert disc.status_code == 200
            assert disc.json()["connected"] is False
            assert disc.json()["status"] == "DISCONNECTED"

            # Revoked bridge_token must immediately return 401
            revoked_call = await client.get(
                "/api/v2/integrations/bridge/opex",
                headers={"Authorization": f"Bearer {bridge_token}"},
            )
            assert revoked_call.status_code == 401

            # Verify zero data loss: commissionreportin & bridge_sku_links & FBO warehouse remain
            async with tenant_tx(app_pool, t_id) as conn:
                cur_doc = await conn.execute(
                    "SELECT COUNT(*) FROM documents "
                    "WHERE tenant_id = %s AND doc_type = 'commissionreportin'",
                    (t_id,),
                )
                doc_cnt = await cur_doc.fetchone()
                assert doc_cnt is not None
                assert doc_cnt[0] == 1
                cur_links = await conn.execute(
                    "SELECT COUNT(*) FROM bridge_sku_links WHERE tenant_id = %s",
                    (t_id,),
                )
                links_cnt = await cur_links.fetchone()
                assert links_cnt is not None
                assert links_cnt[0] >= 1
    finally:
        await _cleanup_bridge_tenant(admin_pool, t_id)


async def test_bridge_pairing_code_url_and_order_commitment_outbox_hooks(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    from bormosklad.modules.integrations.bormostats_bridge.service import generate_pairing_code

    t_id, org_id, cp_id = await _seed_tenant_org_cp(admin_pool, f"pair-{uuid4().hex[:6]}")
    try:
        wh = await create_warehouse(app_pool, t_id, WarehouseCreate(name="Main WH", code="MAIN"))
        item = await create_assortment(
            app_pool,
            t_id,
            AssortmentCreate(kind="product", name="Order Item", article="ORD-1"),
        )
        pairing = generate_pairing_code(t_id, base_url="http://bormostats-peer:8001")

        app = create_app()
        app.state.db_pool = app_pool
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Connect using ONLY pairing_code (no peer_base_url, no Bearer token)
            resp = await client.post(
                "/api/v2/integrations/bridge/connect",
                json={"pairing_code": pairing.pairing_code},
            )
            assert resp.status_code == 200
            assert resp.json()["connected"] is True
            assert resp.json()["peer_base_url"] == "http://bormostats-peer:8001"

        # Clear initial reconcile job, then post customerorder & purchaseorder
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM procrastinate_jobs WHERE args->>'tenant_id' = %s",
                (str(t_id),),
            )

        await create_document(
            app_pool,
            t_id,
            DocumentCreate(
                doc_type="purchaseorder",
                doc_number="PO-BRIDGE-1",
                applicable=True,
                organization_id=org_id,
                counterparty_id=cp_id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=item.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )
        async with admin_pool.connection() as conn:
            cur = await conn.execute(
                """
                SELECT COUNT(*) FROM procrastinate_jobs
                WHERE task_name = 'integrations.bridge_push_cogs'
                  AND args->>'tenant_id' = %s
                """,
                (str(t_id),),
            )
            row = await cur.fetchone()
            assert row is not None
            assert row[0] >= 1

        # Test peer-issued pairing_code with org_id + url (no tid):
        # forged signature must be rejected (403); valid shared-secret HMAC must succeed (200).
        import base64
        import hashlib
        import hmac
        import json
        import os
        from datetime import UTC, datetime, timedelta

        peer_payload = {
            "org_id": "stats-org-99",
            "jti": f"stats-{uuid4().hex}",
            "exp": int((datetime.now(UTC) + timedelta(minutes=10)).timestamp()),
            "url": "http://bormostats-from-code:8001",
        }
        b64_peer = (
            base64.urlsafe_b64encode(json.dumps(peer_payload).encode("utf-8"))
            .decode("ascii")
            .rstrip("=")
        )
        shared_secret = "integration-test-bridge-shared-secret"
        valid_sig = hmac.new(
            shared_secret.encode("utf-8"), b64_peer.encode("ascii"), hashlib.sha256
        ).hexdigest()
        forged_peer_code = f"bbp_{b64_peer}.peersig"
        valid_peer_code = f"bbp_{b64_peer}.{valid_sig}"
        admin_token = issue_scoped_token(tenant_id=t_id, can_view_cost=True, scopes=("*",))

        from bormosklad.core.config import reset_settings_cache

        prev_secret = os.environ.get("BORMO_BRIDGE_SHARED_SECRET")
        os.environ["BORMO_BRIDGE_SHARED_SECRET"] = shared_secret
        reset_settings_cache()
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                forged_resp = await client.post(
                    "/api/v2/integrations/bridge/connect",
                    headers={"Authorization": f"Bearer {admin_token}"},
                    json={"pairing_code": forged_peer_code},
                )
                assert forged_resp.status_code == 403

                p_resp = await client.post(
                    "/api/v2/integrations/bridge/connect",
                    headers={"Authorization": f"Bearer {admin_token}"},
                    json={"pairing_code": valid_peer_code},
                )
                assert p_resp.status_code == 200
                assert p_resp.json()["peer_base_url"] == "http://bormostats-from-code:8001"
                assert p_resp.json()["peer_organization_id"] == "stats-org-99"
        finally:
            if prev_secret is None:
                os.environ.pop("BORMO_BRIDGE_SHARED_SECRET", None)
            else:
                os.environ["BORMO_BRIDGE_SHARED_SECRET"] = prev_secret
            reset_settings_cache()
    finally:
        await _cleanup_bridge_tenant(admin_pool, t_id)
