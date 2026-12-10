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
        assert cp_bals[0].balance_minor == 1000_0000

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
