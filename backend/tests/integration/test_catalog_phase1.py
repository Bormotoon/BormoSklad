"""Integration tests for Phase 1 catalog entities, bundles, and barcode lookup."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney, Qty
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
    AssortmentCreate,
    BundleComponentInput,
    ContractCreate,
    CounterpartyCreate,
    CounterpartyUpdate,
    OrganizationCreate,
    PriceTypeCreate,
    ProductFolderCreate,
    ProjectCreate,
)
from bormosklad.modules.catalog.service import (
    create_assortment,
    create_contract,
    create_counterparty,
    create_organization,
    create_price_type,
    create_product_folder,
    create_project,
    find_assortment_by_barcode,
    get_bundle_components,
    list_product_folders,
    set_bundle_components,
    update_counterparty,
)
from bormosklad.modules.iam.schemas import TenantCreate
from bormosklad.modules.iam.service import create_tenant

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


@pytest.mark.integration
async def test_catalog_bundles_barcodes_and_counterparties(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-p1-cat-{uuid7().hex[:8]}", name="P1 Catalog"),
    )
    try:
        folder = await create_product_folder(
            app_pool, tenant.id, ProductFolderCreate(name="Electronics", code="EL")
        )
        assert len(await list_product_folders(app_pool, tenant.id)) == 1

        pt = await create_price_type(app_pool, tenant.id, PriceTypeCreate(name="Wholesale"))
        assert pt.name == "Wholesale"

        comp = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(
                kind="product",
                folder_id=folder.id,
                name="USB Cable",
                barcodes=[{"type": "EAN13", "value": "4600000000012"}],
            ),
        )
        serial_comp = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(kind="product", name="Phone", tracking_type="SERIAL"),
        )
        bundle = await create_assortment(
            app_pool,
            tenant.id,
            AssortmentCreate(
                kind="bundle",
                name="Starter Kit",
                bundle_overhead_minor=MinorMoney(50_0000),
            ),
        )

        # Barcode search
        found_bc = await find_assortment_by_barcode(app_pool, tenant.id, "4600000000012")
        assert [x.id for x in found_bc] == [comp.id]

        # Bundle forbids SERIAL components
        with pytest.raises(BormoSkladError):
            await set_bundle_components(
                app_pool,
                tenant.id,
                bundle.id,
                [BundleComponentInput(component_id=serial_comp.id, quantity=Qty(Decimal("1")))],
            )

        # Valid bundle component
        comps = await set_bundle_components(
            app_pool,
            tenant.id,
            bundle.id,
            [BundleComponentInput(component_id=comp.id, quantity=Qty(Decimal("2")))],
        )
        assert len(comps) == 1
        assert len(await get_bundle_components(app_pool, tenant.id, bundle.id)) == 1

        # Counterparty, Organization, Contract, Project
        org = await create_organization(
            app_pool,
            tenant.id,
            OrganizationCreate(name="OOO Romashka", inn="7700000001"),
        )
        cp = await create_counterparty(
            app_pool,
            tenant.id,
            CounterpartyCreate(name="OOO Buyer", inn="7700000002", phone="+79990000000"),
        )
        cp_upd = await update_counterparty(
            app_pool,
            tenant.id,
            cp.id,
            CounterpartyUpdate(phone=None),
        )
        assert cp_upd is not None
        assert cp_upd.phone is None
        assert cp_upd.inn == "7700000002"

        contract = await create_contract(
            app_pool,
            tenant.id,
            ContractCreate(name="Contract #1", organization_id=org.id, counterparty_id=cp.id),
        )
        assert contract.organization_id == org.id

        proj = await create_project(app_pool, tenant.id, ProjectCreate(name="Q1 Launch"))
        assert proj.name == "Q1 Launch"
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM bundle_components WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM assortment WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM product_folders WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM price_types WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM contracts WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM counterparties WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM organizations WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM projects WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))


@pytest.mark.integration
async def test_currencies_cbr_sync_discounts_and_bonuses(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    from bormosklad.core.db import tenant_tx
    from bormosklad.core.money import MinorMoney
    from bormosklad.modules.catalog.currencies_discounts import (
        BonusTransactionCreate,
        DiscountCreate,
        calculate_effective_discount_bps,
        create_bonus_transaction,
        create_discount,
        get_counterparty_bonus_balance,
        parse_cbr_daily_xml,
        sync_cbr_rates,
    )

    sample_xml = (
        '<?xml version="1.0" encoding="windows-1251"?>'
        '<ValCurs Date="10.12.2026" name="Foreign Currency Market">'
        '<Valute ID="R01235">'
        "<NumCode>840</NumCode>"
        "<CharCode>USD</CharCode>"
        "<Nominal>1</Nominal>"
        "<Name>Доллар США</Name>"
        "<Value>92,4567</Value>"
        "</Valute>"
        '<Valute ID="R01375">'
        "<NumCode>156</NumCode>"
        "<CharCode>CNY</CharCode>"
        "<Nominal>10</Nominal>"
        "<Name>Китайский юань</Name>"
        "<Value>127,5000</Value>"
        "</Valute>"
        "</ValCurs>"
    ).encode("windows-1251")

    parsed = parse_cbr_daily_xml(sample_xml)
    assert parsed == [("USD", 1, Decimal("92.4567")), ("CNY", 10, Decimal("127.5000"))]

    tenant = await create_tenant(
        app_pool,
        TenantCreate(slug=f"test-fx-{uuid7().hex[:8]}", name="FX & Discounts Tenant"),
    )
    try:
        synced = await sync_cbr_rates(app_pool, tenant.id, sample_xml)
        assert len(synced) == 2
        by_code = {c.code: c for c in synced}
        assert by_code["USD"].rate == Decimal("92.4567")
        assert by_code["CNY"].multiplicity == 10

        cp = await create_counterparty(app_pool, tenant.id, CounterpartyCreate(name="VIP Buyer"))

        # Accumulation discount: 5% at >= 1000 RUB (10_000_000 minor), 10% at >= 5000 RUB
        await create_discount(
            app_pool,
            tenant.id,
            DiscountCreate(
                name="VIP Accumulation",
                discount_type="accumulation",
                levels_json=[
                    {"threshold_minor": 10_000_000, "discount_bps": 500},
                    {"threshold_minor": 50_000_000, "discount_bps": 1000},
                ],
            ),
        )
        await create_discount(
            app_pool,
            tenant.id,
            DiscountCreate(name="Base Personal", discount_type="personal", discount_bps=200),
        )

        async with tenant_tx(app_pool, tenant.id) as conn:
            bps_low = await calculate_effective_discount_bps(
                conn, tenant_id=tenant.id, counterparty_id=cp.id, line_sum_minor=MinorMoney(500_000)
            )
            assert bps_low == 200
            bps_mid = await calculate_effective_discount_bps(
                conn,
                tenant_id=tenant.id,
                counterparty_id=cp.id,
                line_sum_minor=MinorMoney(12_000_000),
            )
            assert bps_mid == 500

        # Bonus transactions: earn 500 RUB, spend 150 RUB -> balance 350 RUB
        await create_bonus_transaction(
            app_pool,
            tenant.id,
            BonusTransactionCreate(
                counterparty_id=cp.id,
                transaction_type="EARNING",
                bonus_value_minor=MinorMoney(500_0000),
            ),
        )
        await create_bonus_transaction(
            app_pool,
            tenant.id,
            BonusTransactionCreate(
                counterparty_id=cp.id,
                transaction_type="SPENDING",
                bonus_value_minor=MinorMoney(150_0000),
            ),
        )
        bal = await get_counterparty_bonus_balance(app_pool, tenant.id, cp.id)
        assert bal == MinorMoney(350_0000)
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM bonus_transactions WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM discounts WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM currencies WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM counterparties WHERE tenant_id = %s", (tenant.id,))
            await conn.execute("DELETE FROM tenants WHERE id = %s", (tenant.id,))
