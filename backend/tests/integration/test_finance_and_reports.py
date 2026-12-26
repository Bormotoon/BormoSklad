"""Integration tests for P2-01 (finance, settlements, Cashflow, P&L) & P2-02 (reports)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    CounterpartyCreate,
    OrganizationCreate,
    WarehouseCreate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_counterparty,
    create_organization,
    create_warehouse,
)
from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
from bormosklad.modules.finance.schemas import PaymentArticleCreate, PaymentCreate
from bormosklad.modules.finance.service import (
    create_payment,
    create_payment_article,
    get_cashflow_report,
    get_pnl_report,
    list_counterparty_balances,
)
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant
from bormosklad.modules.reporting.service import (
    get_profitability_report,
    get_stock_report,
    get_turnover_report,
)
from bormosklad.services.posting import create_document

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_finance_settlements_cashflow_pnl_and_reports(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-fin-{uuid7().hex[:8]}", name="Finance Tenant"),
    )
    try:
        wh = await create_warehouse(app_pool, tenant.id, WarehouseCreate(name="Main"))
        org = await create_organization(app_pool, tenant.id, OrganizationCreate(name="Org Fin"))
        cp = await create_counterparty(app_pool, tenant.id, CounterpartyCreate(name="Client Fin"))
        sku = await create_assortment(app_pool, tenant.id, AssortmentCreate(name="Coffee"))
        art = await create_payment_article(
            app_pool, tenant.id, PaymentArticleCreate(name="Rent", kind="EXPENSE")
        )

        t0 = datetime.now(UTC) - timedelta(days=5)
        t1 = t0 + timedelta(days=1)

        await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="supply",
                doc_number="FIN-SUP-1",
                moment=t0,
                applicable=True,
                organization_id=org.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("10")),
                        price_minor=MinorMoney(100_0000),
                    )
                ],
            ),
        )
        dem = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="demand",
                doc_number="FIN-DEM-1",
                moment=t1,
                applicable=True,
                organization_id=org.id,
                counterparty_id=cp.id,
                warehouse_id=wh.id,
                positions=[
                    DocumentLineCreate(
                        assortment_id=sku.id,
                        quantity=Qty(Decimal("4")),
                        price_minor=MinorMoney(250_0000),
                    )
                ],
            ),
        )

        # PaymentIn 1000 RUB, CashOut 200 RUB (expense)
        await create_payment(
            app_pool,
            tenant.id,
            PaymentCreate(
                doc_type="paymentin",
                doc_number="PAY-IN-1",
                moment=t1,
                organization_id=org.id,
                counterparty_id=cp.id,
                linked_doc_id=dem.id,
                amount_minor=MinorMoney(1000_0000),
            ),
        )
        await create_payment(
            app_pool,
            tenant.id,
            PaymentCreate(
                doc_type="cashout",
                doc_number="CASH-OUT-1",
                moment=t1,
                organization_id=org.id,
                article_id=art.id,
                amount_minor=MinorMoney(200_0000),
            ),
        )

        cp_bals = await list_counterparty_balances(app_pool, tenant.id)
        assert len(cp_bals) == 1
        # Unified T4.3 sign convention: demand (+1000) + paymentin (-1000) = 0 debt
        assert cp_bals[0].balance_minor == 0

        cf = await get_cashflow_report(
            app_pool, tenant.id, t0 - timedelta(days=1), t1 + timedelta(days=1)
        )
        assert cf.inflow_minor == 1000_0000
        assert cf.outflow_minor == 200_0000
        assert cf.net_cashflow_minor == 800_0000

        pnl = await get_pnl_report(
            app_pool, tenant.id, t0 - timedelta(days=1), t1 + timedelta(days=1)
        )
        assert pnl.revenue_minor == 1000_0000
        assert pnl.cogs_minor == 400_0000
        assert pnl.gross_profit_minor == 600_0000
        assert pnl.net_profit_minor == 400_0000

        stock_r = await get_stock_report(app_pool, tenant.id, can_view_cost=False)
        assert len(stock_r) == 1
        assert stock_r[0].stock_qty == Decimal("6.000000")
        assert stock_r[0].total_cost_minor is None
        assert stock_r[0].avg_age_days >= 4

        turn_r = await get_turnover_report(
            app_pool, tenant.id, t0 - timedelta(days=1), t1 + timedelta(days=1)
        )
        assert turn_r[0].inward_qty == Decimal("10.000000")
        assert turn_r[0].outward_qty == Decimal("4.000000")

        prof_r = await get_profitability_report(
            app_pool, tenant.id, t0 - timedelta(days=1), t1 + timedelta(days=1)
        )
        assert prof_r[0].profit_minor == 600_0000
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM counterparty_balances WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM finance_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM payment_articles WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM fifo_cost_layers WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM stock_balances WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM document_lines WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM counterparties WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM warehouses WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))


@pytest.mark.integration
async def test_bank_exchange_import_idempotent_and_links_document(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    from bormosklad.core.db import tenant_tx
    from bormosklad.modules.finance.bank_exchange import import_bank_statement_in_tx

    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-bank-{uuid7().hex[:8]}", name="Bank Tenant"),
    )
    try:
        org = await create_organization(
            app_pool,
            tenant.id,
            OrganizationCreate(name="OOO MyOrg", inn="7707654321"),
        )
        inv_doc = await create_document(
            app_pool,
            tenant.id,
            DocumentCreate(
                doc_type="invoiceout",
                doc_number="INV-900",
                applicable=True,
                organization_id=org.id,
            ),
        )
        statement = (
            "1CClientBankExchange\n"
            "ВерсияФормата=1.03\n"
            "Кодировка=UTF-8\n"
            "СекцияДокумент=Платежное поручение\n"
            "Номер=901\n"
            "Дата=10.12.2026\n"
            "Сумма=1000.00\n"
            "Плательщик1=ООО Новый Клиент\n"
            "ПлательщикИНН=7711223344\n"
            "ПлательщикСчет=40702810200000000002\n"
            "Получатель1=OOO MyOrg\n"
            "ПолучательИНН=7707654321\n"
            "ПолучательСчет=40702810100000000001\n"
            "НазначениеПлатежа=Оплата по счету № INV-900\n"
            "КонецДокумента\n"
            "КонецФайла\n"
        )
        async with tenant_tx(app_pool, tenant.id) as conn:
            res1 = await import_bank_statement_in_tx(
                conn, tenant.id, statement, organization_id=org.id
            )
            assert res1.parsed_count == 1
            assert res1.imported_count == 1
            assert res1.created_counterparties == 1
            assert len(res1.payment_ids) == 1
            linked_row = await (
                await conn.execute(
                    "SELECT linked_doc_id FROM finance_ledger WHERE tenant_id = %s AND id = %s",
                    (tenant.id, res1.payment_ids[0]),
                )
            ).fetchone()
            assert linked_row == (inv_doc.id,)

            # Re-importing the exact same statement must be idempotent
            res2 = await import_bank_statement_in_tx(
                conn, tenant.id, statement, organization_id=org.id
            )
            assert res2.imported_count == 0
            assert res2.skipped_duplicates == 1
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM counterparty_balances WHERE tenant_id = %s", (tenant.id,)
            )
            await conn.execute("DELETE FROM finance_ledger WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM documents WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM counterparties WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))


@pytest.mark.integration
async def test_f4_multicurrency_usd_jpy_pnl_profit_settlements_olap(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from bormosklad.core.db import tenant_tx
    from bormosklad.core.money import MinorMoney, Qty
    from bormosklad.core.uuid7 import uuid7
    from bormosklad.modules.catalog.schemas import AssortmentCreate, WarehouseCreate
    from bormosklad.modules.catalog.service import create_assortment, create_warehouse
    from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
    from bormosklad.modules.finance.schemas import PaymentCreate, PaymentUpdate
    from bormosklad.modules.finance.service import (
        create_payment,
        delete_payment,
        get_pnl_report,
        list_counterparty_balances,
        update_payment,
    )
    from bormosklad.modules.iam.schemas import TenantCreate
    from bormosklad.modules.iam.service import create_tenant
    from bormosklad.modules.reporting.olap import build_olap_profit_mart
    from bormosklad.modules.reporting.service import (
        get_counterparty_settlements_report,
        get_profitability_report,
    )
    from bormosklad.services.posting import create_document

    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="F4 MultiCurr Corp", slug=f"f4-mc-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id
    wh = await create_warehouse(app_pool, t_id, WarehouseCreate(name="F4 WH"))
    item = await create_assortment(app_pool, t_id, AssortmentCreate(name="F4 SKU", kind="product"))
    org_id = uuid7()
    cp_id = uuid7()
    async with tenant_tx(app_pool, t_id) as conn:
        await conn.execute(
            "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, 'F4 Org')",
            (org_id, t_id),
        )
        await conn.execute(
            "INSERT INTO counterparties (id, tenant_id, name) VALUES (%s, %s, 'F4 CP')",
            (cp_id, t_id),
        )
        await conn.execute(
            """
            INSERT INTO currencies (id, tenant_id, code, name, rate, multiplicity, is_indirect)
            VALUES
                (%s, %s, 'USD', 'US Dollar', 100.0, 1, FALSE),
                (%s, %s, 'JPY', 'Japanese Yen', 60.0, 100, FALSE)
            """,
            (uuid7(), t_id, uuid7(), t_id),
        )

    now = datetime.now(UTC)
    # Supply 10 units @ 100.00 RUB each (100_000 minor = 1000.00 RUB total)
    await create_document(
        app_pool,
        t_id,
        DocumentCreate(
            doc_type="supply",
            doc_number="SUP-F4",
            organization_id=org_id,
            warehouse_id=wh.id,
            counterparty_id=cp_id,
            moment=now - timedelta(hours=3),
            applicable=True,
            positions=[
                DocumentLineCreate(
                    assortment_id=item.id,
                    quantity=Qty(Decimal("10")),
                    price_minor=MinorMoney(10000),
                )
            ],
        ),
    )
    # Demand 1: 1 unit @ 10.00 USD (1000 minor * 100/1 = 100_000 minor = 1000.00 RUB)
    await create_document(
        app_pool,
        t_id,
        DocumentCreate(
            doc_type="demand",
            doc_number="DEM-USD",
            organization_id=org_id,
            warehouse_id=wh.id,
            counterparty_id=cp_id,
            currency_code="USD",
            currency_rate=Decimal("100.0"),
            moment=now - timedelta(hours=2),
            applicable=True,
            positions=[
                DocumentLineCreate(
                    assortment_id=item.id,
                    quantity=Qty(Decimal("1")),
                    price_minor=MinorMoney(1000),
                )
            ],
        ),
    )
    # Demand 2: 1 unit @ 100.00 JPY (10_000 minor * 60/100 = 6_000 minor = 60.00 RUB)
    await create_document(
        app_pool,
        t_id,
        DocumentCreate(
            doc_type="demand",
            doc_number="DEM-JPY",
            organization_id=org_id,
            warehouse_id=wh.id,
            counterparty_id=cp_id,
            currency_code="JPY",
            currency_rate=Decimal("60.0"),
            moment=now - timedelta(hours=1),
            applicable=True,
            positions=[
                DocumentLineCreate(
                    assortment_id=item.id,
                    quantity=Qty(Decimal("1")),
                    price_minor=MinorMoney(10000),
                )
            ],
        ),
    )
    # Expected total revenue in RUB minor = 100_000 + 6_000 = 106_000
    from_dt = now - timedelta(days=1)
    to_dt = now + timedelta(days=1)

    pnl = await get_pnl_report(app_pool, t_id, from_dt, to_dt)
    assert int(pnl.revenue_minor) == 106_000

    prof = await get_profitability_report(app_pool, t_id, from_dt, to_dt, group_by="product")
    assert len(prof) == 1
    assert int(prof[0].revenue_minor) == 106_000

    # ABAC warehouse filter excludes documents from another warehouse
    other_wh = uuid7()
    prof_abac = await get_profitability_report(
        app_pool, t_id, from_dt, to_dt, group_by="product", allowed_warehouse_ids=[other_wh]
    )
    assert prof_abac == []

    olap = await build_olap_profit_mart(app_pool, t_id, from_dt, to_dt)
    assert len(olap) == 1
    assert int(olap[0]["revenue_minor"]) == 106_000

    # Settlement cycle: paymentin + PUT + DELETE + equality with counterparty_balances
    pay = await create_payment(
        app_pool,
        t_id,
        PaymentCreate(
            doc_type="paymentin",
            doc_number="PIN-F4",
            organization_id=org_id,
            counterparty_id=cp_id,
            amount_minor=MinorMoney(20000),
            applicable=True,
        ),
    )
    pay2 = await create_payment(
        app_pool,
        t_id,
        PaymentCreate(
            doc_type="paymentin",
            doc_number="PIN-F4-2",
            organization_id=org_id,
            counterparty_id=cp_id,
            amount_minor=MinorMoney(5000),
            applicable=True,
        ),
    )
    await update_payment(app_pool, t_id, pay.id, PaymentUpdate(amount_minor=MinorMoney(15000)))
    assert await delete_payment(app_pool, t_id, pay2.id) is True

    balances = await list_counterparty_balances(app_pool, t_id)
    settlements = await get_counterparty_settlements_report(app_pool, t_id)
    assert len(balances) == 1
    assert len(settlements) == 1
    assert int(balances[0].balance_minor) == int(settlements[0].balance_minor)
    # 106_000 (demands) - 100_000 (supply) - 15_000 (paymentin) = -9_000
    assert int(balances[0].balance_minor) == -9_000


@pytest.mark.integration
async def test_f4_move_cascade_circular_and_checkpoint_chain(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    from datetime import UTC, date, datetime
    from decimal import Decimal

    from bormosklad.core.db import tenant_tx
    from bormosklad.core.money import MinorMoney, Qty
    from bormosklad.core.uuid7 import uuid7
    from bormosklad.modules.catalog.schemas import AssortmentCreate, WarehouseCreate
    from bormosklad.modules.catalog.service import create_assortment, create_warehouse
    from bormosklad.modules.costing.checkpoints import (
        find_clean_checkpoint_before,
        generate_monthly_checkpoint,
    )
    from bormosklad.modules.costing.replay import replay_sku_from_checkpoint
    from bormosklad.modules.docs.schemas import DocumentCreate, DocumentLineCreate
    from bormosklad.modules.iam.schemas import TenantCreate
    from bormosklad.modules.iam.service import create_tenant
    from bormosklad.modules.inventory.repository import lock_stock_balances
    from bormosklad.services.posting import create_document

    tenant = await create_tenant(
        admin_pool,
        TenantCreate(name="F4 Cascade Corp", slug=f"f4-cas-{uuid7().hex[-8:]}"),
    )
    t_id = tenant.id
    wh1 = await create_warehouse(app_pool, t_id, WarehouseCreate(name="WH1"))
    wh2 = await create_warehouse(app_pool, t_id, WarehouseCreate(name="WH2"))
    sku = await create_assortment(
        app_pool, t_id, AssortmentCreate(name="Cascade SKU", kind="product")
    )
    org_id = uuid7()
    async with tenant_tx(app_pool, t_id) as conn:
        await conn.execute(
            "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, 'F4 Org')",
            (org_id, t_id),
        )

    # Month N: 2025-01 supply 3 @ 100.00 RUB
    t_jan = datetime(2025, 1, 10, 12, 0, tzinfo=UTC)
    await create_document(
        app_pool,
        t_id,
        DocumentCreate(
            doc_type="supply",
            doc_number="SUP-JAN",
            organization_id=org_id,
            warehouse_id=wh1.id,
            moment=t_jan,
            applicable=True,
            positions=[
                DocumentLineCreate(
                    assortment_id=sku.id,
                    quantity=Qty(Decimal("3")),
                    price_minor=MinorMoney(10000),
                )
            ],
        ),
    )
    # Circular move with indivisible overhead: wh1 -> wh2, then wh2 -> wh1
    await create_document(
        app_pool,
        t_id,
        DocumentCreate(
            doc_type="move",
            doc_number="MOV-1",
            organization_id=org_id,
            warehouse_id=wh1.id,
            target_wh_id=wh2.id,
            overhead_minor=MinorMoney(101),
            moment=datetime(2025, 1, 12, 12, 0, tzinfo=UTC),
            applicable=True,
            positions=[
                DocumentLineCreate(
                    assortment_id=sku.id,
                    quantity=Qty(Decimal("2")),
                    price_minor=MinorMoney(0),
                )
            ],
        ),
    )
    await create_document(
        app_pool,
        t_id,
        DocumentCreate(
            doc_type="move",
            doc_number="MOV-2",
            organization_id=org_id,
            warehouse_id=wh2.id,
            target_wh_id=wh1.id,
            moment=datetime(2025, 1, 15, 12, 0, tzinfo=UTC),
            applicable=True,
            positions=[
                DocumentLineCreate(
                    assortment_id=sku.id,
                    quantity=Qty(Decimal("1")),
                    price_minor=MinorMoney(0),
                )
            ],
        ),
    )

    # Month N+1: 2025-02 demand 1 unit from wh1
    await create_document(
        app_pool,
        t_id,
        DocumentCreate(
            doc_type="demand",
            doc_number="DEM-FEB",
            organization_id=org_id,
            warehouse_id=wh1.id,
            moment=datetime(2025, 2, 10, 12, 0, tzinfo=UTC),
            applicable=True,
            positions=[
                DocumentLineCreate(
                    assortment_id=sku.id,
                    quantity=Qty(Decimal("1")),
                    price_minor=MinorMoney(50000),
                )
            ],
        ),
    )

    # Build clean checkpoint for Jan (Month N), then Feb (Month N+1) on top of Jan
    async with tenant_tx(app_pool, t_id) as conn:
        await generate_monthly_checkpoint(
            conn,
            tenant_id=t_id,
            warehouse_id=wh1.id,
            assortment_id=sku.id,
            checkpoint_month=date(2025, 1, 1),
        )
        cp_jan = await find_clean_checkpoint_before(
            conn, t_id, wh1.id, sku.id, datetime(2025, 2, 1, tzinfo=UTC)
        )
        assert cp_jan is not None
        assert cp_jan.is_dirty is False
        assert cp_jan.balance_qty == Decimal("2")

        await generate_monthly_checkpoint(
            conn,
            tenant_id=t_id,
            warehouse_id=wh1.id,
            assortment_id=sku.id,
            checkpoint_month=date(2025, 2, 1),
        )
        cp_feb = await find_clean_checkpoint_before(
            conn, t_id, wh1.id, sku.id, datetime(2025, 3, 1, tzinfo=UTC)
        )
        assert cp_feb is not None
        assert cp_feb.is_dirty is False
        assert cp_feb.balance_qty == Decimal("1")
        assert cp_feb.checkpoint_month == date(2025, 2, 1)

        # Replay on wh1 terminates cleanly even with circular move history
        await lock_stock_balances(conn, t_id, [(wh1.id, sku.id)])
        replayed = await replay_sku_from_checkpoint(
            conn, tenant_id=t_id, warehouse_id=wh1.id, assortment_id=sku.id, cascade_depth=0
        )
        assert replayed >= 0
