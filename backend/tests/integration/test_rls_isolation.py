"""PostgreSQL 18+ FORCE ROW LEVEL SECURITY integration tests (P0-02).

Verifies:
1. `bormosklad_app` is non-superuser, non-BYPASSRLS, and all 15 tenant tables have
   BOTH `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`.
2. Queries without `SET LOCAL app.tenant_id` return 0 rows.
3. Tenant A cannot read, update, or delete Tenant B's rows in ANY of the 15 tenant tables.
4. `INSERT` with a foreign `tenant_id` inside `tenant_tx` is rejected by `WITH CHECK`.
5. `tenant_tx` resets `app.tenant_id` after commit and rollback (PgBouncer pooling safe).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql

from bormosklad.core.db import create_db_pool, tenant_tx
from tests.conftest import APP_DATABASE_URL

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

pytestmark = pytest.mark.integration

ALL_TENANT_TABLES: tuple[str, ...] = (
    "departments",
    "assortment",
    "bundle_components",
    "warehouses",
    "warehouse_slots",
    "documents",
    "document_lines",
    "document_links",
    "stock_ledger",
    "fifo_cost_layers",
    "monthly_cost_checkpoints",
    "stock_balances",
    "stock_lot_slot_balances",
    "stock_sync_state",
    "entity_attribute_index",
    "bridge_connections",
    "bridge_sku_links",
)

CORE_TABLES_WITHOUT_CONTEXT: tuple[str, ...] = (
    "departments",
    "warehouses",
    "assortment",
    "documents",
    "stock_ledger",
    "stock_balances",
)


@dataclass(frozen=True)
class SeededTenants:
    tenant_a: UUID
    tenant_b: UUID
    dept_a: UUID
    dept_b: UUID
    wh_a: UUID
    wh_b: UUID
    item_a: UUID
    item_b: UUID
    doc_a1: UUID
    doc_b1: UUID


async def _seed_tenant_data(
    conn: AsyncConnection,
    tenant_id: UUID,
    slug: str,
) -> tuple[UUID, UUID, UUID, UUID]:
    """Seed one complete row graph across all 15 tenant tables using superuser conn."""
    now = datetime.now(UTC)
    dept_id = uuid4()
    wh_id = uuid4()
    slot_id = uuid4()
    item_id = uuid4()
    bundle_id = uuid4()
    doc1_id = uuid4()
    doc2_id = uuid4()
    line_id = uuid4()
    layer_id = uuid4()
    channel_id = uuid4()
    attr_id = uuid4()
    org_id = uuid4()

    await conn.execute(
        "INSERT INTO tenants (id, slug, name) VALUES (%s, %s, %s)",
        (tenant_id, slug, f"Tenant {slug}"),
    )
    await conn.execute(
        "INSERT INTO organizations (id, tenant_id, name) VALUES (%s, %s, %s)",
        (org_id, tenant_id, f"Org {slug}"),
    )
    await conn.execute(
        "INSERT INTO departments (id, tenant_id, name) VALUES (%s, %s, %s)",
        (dept_id, tenant_id, f"Dept {slug}"),
    )
    await conn.execute(
        "INSERT INTO warehouses (id, tenant_id, name, code) VALUES (%s, %s, %s, %s)",
        (wh_id, tenant_id, f"WH {slug}", f"WH-{slug[:8]}"),
    )
    await conn.execute(
        """
        INSERT INTO warehouse_slots (id, tenant_id, warehouse_id, zone_name, name)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (slot_id, tenant_id, wh_id, "A", f"A-01-{slug[:6]}"),
    )
    await conn.execute(
        """
        INSERT INTO assortment (id, tenant_id, kind, name, code, buy_price_minor)
        VALUES (%s, %s, 'product', %s, %s, 1000000)
        """,
        (item_id, tenant_id, f"Product {slug}", f"SKU-{slug[:8]}"),
    )
    await conn.execute(
        """
        INSERT INTO assortment (id, tenant_id, kind, name, code)
        VALUES (%s, %s, 'bundle', %s, %s)
        """,
        (bundle_id, tenant_id, f"Bundle {slug}", f"BND-{slug[:8]}"),
    )
    await conn.execute(
        """
        INSERT INTO bundle_components (tenant_id, bundle_id, component_id, quantity)
        VALUES (%s, %s, %s, %s)
        """,
        (tenant_id, bundle_id, item_id, Decimal("2.000000")),
    )
    await conn.execute(
        """
        INSERT INTO documents (
            id, tenant_id, doc_type, doc_number, moment, applicable, organization_id, warehouse_id
        )
        VALUES (%s, %s, 'supply', %s, %s, TRUE, %s, %s)
        """,
        (doc1_id, tenant_id, f"SUP-{slug[:8]}-1", now, org_id, wh_id),
    )
    await conn.execute(
        """
        INSERT INTO documents (
            id, tenant_id, doc_type, doc_number, moment, applicable, organization_id, warehouse_id
        )
        VALUES (%s, %s, 'demand', %s, %s, FALSE, %s, %s)
        """,
        (doc2_id, tenant_id, f"DEM-{slug[:8]}-2", now, org_id, wh_id),
    )
    await conn.execute(
        """
        INSERT INTO document_lines (
            id, tenant_id, document_id, line_no, assortment_id, slot_id, quantity, price_minor
        )
        VALUES (%s, %s, %s, 1, %s, %s, %s, 1000000)
        """,
        (line_id, tenant_id, doc1_id, item_id, slot_id, Decimal("5.000000")),
    )
    await conn.execute(
        """
        INSERT INTO document_links (tenant_id, parent_doc_id, child_doc_id, link_type)
        VALUES (%s, %s, %s, 'supply_to_demand')
        """,
        (tenant_id, doc1_id, doc2_id),
    )
    seq_row = await (
        await conn.execute(
            """
            INSERT INTO stock_ledger (
                tenant_id, warehouse_id, slot_id, assortment_id, document_id, doc_line_id,
                doc_revision, doc_type, moment, direction, qty_delta,
                inward_unit_cost_minor, computed_cost_minor
            )
            VALUES (%s, %s, %s, %s, %s, %s, 1, 'supply', %s, 1, %s, 1000000, 5000000)
            RETURNING seq_id
            """,
            (tenant_id, wh_id, slot_id, item_id, doc1_id, line_id, now, Decimal("5.000000")),
        )
    ).fetchone()
    assert seq_row is not None
    seq_id = int(seq_row[0])

    await conn.execute(
        """
        INSERT INTO fifo_cost_layers (
            id, tenant_id, warehouse_id, assortment_id, source_ledger_seq,
            receipt_moment, initial_qty, remaining_qty, unit_cost_minor
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1000000)
        """,
        (
            layer_id,
            tenant_id,
            wh_id,
            item_id,
            seq_id,
            now,
            Decimal("5.000000"),
            Decimal("5.000000"),
        ),
    )
    await conn.execute(
        """
        INSERT INTO monthly_cost_checkpoints (
            tenant_id, warehouse_id, assortment_id, checkpoint_month,
            balance_qty, balance_cost_minor, open_layers_state
        )
        VALUES (%s, %s, %s, %s, %s, 5000000, '[]'::jsonb)
        """,
        (tenant_id, wh_id, item_id, date(now.year, now.month, 1), Decimal("5.000000")),
    )
    await conn.execute(
        """
        INSERT INTO stock_balances (
            tenant_id, warehouse_id, assortment_id, stock_qty, total_cost_minor, last_moment
        )
        VALUES (%s, %s, %s, %s, 5000000, %s)
        """,
        (tenant_id, wh_id, item_id, Decimal("5.000000"), now),
    )
    await conn.execute(
        """
        INSERT INTO stock_lot_slot_balances (
            tenant_id, warehouse_id, assortment_id, slot_id, stock_qty
        )
        VALUES (%s, %s, %s, %s, %s)
        """,
        (tenant_id, wh_id, item_id, slot_id, Decimal("5.000000")),
    )
    await conn.execute(
        """
        INSERT INTO marketplace_channels (id, tenant_id, provider, name, warehouse_id)
        VALUES (%s, %s, 'ozon', %s, %s)
        """,
        (channel_id, tenant_id, f"Ch-{slug[:8]}", wh_id),
    )
    await conn.execute(
        """
        INSERT INTO stock_sync_state (
            tenant_id, channel_id, warehouse_id, assortment_id, external_sku, target_qty
        )
        VALUES (%s, %s, %s, %s, %s, 5)
        """,
        (tenant_id, channel_id, wh_id, item_id, f"MP-{slug[:8]}"),
    )
    await conn.execute(
        """
        INSERT INTO entity_attribute_index (
            tenant_id, entity_type, entity_id, attribute_id, val_text
        )
        VALUES (%s, 'product', %s, %s, %s)
        """,
        (tenant_id, item_id, attr_id, f"attr-{slug}"),
    )
    await conn.execute(
        """
        INSERT INTO bridge_connections (
            id, tenant_id, peer_product, peer_base_url, peer_organization_id, local_token_jti
        )
        VALUES (%s, %s, 'bormostats', 'http://bormostats:8001', 'org-1', %s)
        """,
        (uuid4(), tenant_id, f"jti-{slug}"),
    )
    await conn.execute(
        """
        INSERT INTO bridge_sku_links (
            id, tenant_id, assortment_id, offer_id, marketplace
        )
        VALUES (%s, %s, %s, %s, '*')
        """,
        (uuid4(), tenant_id, item_id, f"OFFER-{slug[:8]}"),
    )

    return dept_id, wh_id, item_id, doc1_id


async def _cleanup_tenants(conn: AsyncConnection, tenant_ids: tuple[UUID, UUID]) -> None:
    """Delete seeded test data in reverse FK order using superuser conn."""
    tables_in_delete_order = (
        "bridge_sku_links",
        "bridge_connections",
        "entity_attribute_index",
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
        "departments",
        "organizations",
    )
    for table in tables_in_delete_order:
        await conn.execute(
            sql.SQL("DELETE FROM {} WHERE tenant_id = ANY(%s)").format(sql.Identifier(table)),
            (list(tenant_ids),),
        )
    await conn.execute("DELETE FROM tenants WHERE id = ANY(%s)", (list(tenant_ids),))


@pytest.fixture
async def seeded_two_tenants(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> AsyncGenerator[SeededTenants]:
    """Seed Tenant A and Tenant B across all 15 tenant tables and clean up afterwards."""
    tenant_a = uuid4()
    tenant_b = uuid4()
    slug_a = f"a-{tenant_a.hex[:12]}"
    slug_b = f"b-{tenant_b.hex[:12]}"

    async with admin_pool.connection() as conn, conn.transaction():
        dept_a, wh_a, item_a, doc_a1 = await _seed_tenant_data(conn, tenant_a, slug_a)
        dept_b, wh_b, item_b, doc_b1 = await _seed_tenant_data(conn, tenant_b, slug_b)

    try:
        yield SeededTenants(
            tenant_a=tenant_a,
            tenant_b=tenant_b,
            dept_a=dept_a,
            dept_b=dept_b,
            wh_a=wh_a,
            wh_b=wh_b,
            item_a=item_a,
            item_b=item_b,
            doc_a1=doc_a1,
            doc_b1=doc_b1,
        )
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            await _cleanup_tenants(conn, (tenant_a, tenant_b))


async def test_rls_enabled_and_forced_on_all_tenant_tables(
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """Verify PG18 bootstrap: `bormosklad_app` is non-superuser and all 15 tables have FORCE RLS."""
    async with admin_pool.connection() as conn:
        role_row = await (
            await conn.execute(
                "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'bormosklad_app'"
            )
        ).fetchone()
        assert role_row is not None
        assert role_row == (False, False)

        rows = await (
            await conn.execute(
                """
                SELECT relname, relrowsecurity, relforcerowsecurity
                FROM pg_class
                WHERE relnamespace = 'public'::regnamespace
                  AND relname = ANY(%s)
                """,
                (list(ALL_TENANT_TABLES),),
            )
        ).fetchall()

    by_table = {str(name): (bool(rls), bool(force)) for name, rls, force in rows}
    assert set(by_table) == set(ALL_TENANT_TABLES)
    for table, (rls_enabled, force_rls) in by_table.items():
        assert rls_enabled, f"{table} missing ENABLE ROW LEVEL SECURITY"
        assert force_rls, f"{table} missing FORCE ROW LEVEL SECURITY"


async def test_query_without_tenant_context_returns_zero_rows(
    app_pool: AsyncConnectionPool[AsyncConnection],
    seeded_two_tenants: SeededTenants,
) -> None:
    """Querying under `bormosklad_app` without `SET LOCAL app.tenant_id` MUST return 0 rows."""
    async with app_pool.connection() as conn:
        for table in (*CORE_TABLES_WITHOUT_CONTEXT, *ALL_TENANT_TABLES):
            row = await (
                await conn.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(table)))
            ).fetchone()
            assert row is not None
            assert row[0] == 0, f"Expected 0 rows without tenant context in {table}, got {row[0]}"


async def test_tenant_a_cannot_read_update_or_delete_tenant_b_in_all_15_tables(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
    seeded_two_tenants: SeededTenants,
) -> None:
    """Tenant A cannot SELECT, UPDATE, or DELETE Tenant B rows in any of the 15 tenant tables."""
    async with tenant_tx(app_pool, seeded_two_tenants.tenant_a) as conn:
        for table in ALL_TENANT_TABLES:
            ident = sql.Identifier(table)

            # 1. Explicit filter for Tenant B returns 0 rows
            b_count_row = await (
                await conn.execute(
                    sql.SQL("SELECT COUNT(*) FROM {} WHERE tenant_id = %s").format(ident),
                    (seeded_two_tenants.tenant_b,),
                )
            ).fetchone()
            assert b_count_row is not None
            assert b_count_row[0] == 0, f"Tenant A read Tenant B rows in {table}"

            # 2. Unfiltered SELECT only returns Tenant A's rows
            visible_tenants = await (
                await conn.execute(sql.SQL("SELECT DISTINCT tenant_id FROM {}").format(ident))
            ).fetchall()
            assert visible_tenants == [(seeded_two_tenants.tenant_a,)], (
                f"Unexpected tenant rows visible in {table}: {visible_tenants}"
            )

            # 3. UPDATE targeting Tenant B affects 0 rows (or InsufficientPrivilege on audit_events)
            if table == "audit_events":
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    async with conn.transaction():
                        await conn.execute(
                            sql.SQL(
                                "UPDATE {} SET tenant_id = tenant_id WHERE tenant_id = %s"
                            ).format(ident),
                            (seeded_two_tenants.tenant_b,),
                        )
            else:
                upd_cur = await conn.execute(
                    sql.SQL("UPDATE {} SET tenant_id = tenant_id WHERE tenant_id = %s").format(
                        ident
                    ),
                    (seeded_two_tenants.tenant_b,),
                )
                assert upd_cur.rowcount == 0, f"Tenant A updated Tenant B rows in {table}"

            # 4. DELETE targeting Tenant B affects 0 rows (or InsufficientPrivilege on append-only)
            if table in ("stock_ledger", "audit_events"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    async with conn.transaction():
                        await conn.execute(
                            sql.SQL("DELETE FROM {} WHERE tenant_id = %s").format(ident),
                            (seeded_two_tenants.tenant_b,),
                        )
            else:
                del_cur = await conn.execute(
                    sql.SQL("DELETE FROM {} WHERE tenant_id = %s").format(ident),
                    (seeded_two_tenants.tenant_b,),
                )
                assert del_cur.rowcount == 0, f"Tenant A deleted Tenant B rows in {table}"

    # Verify Tenant B's rows are completely intact via superuser
    async with admin_pool.connection() as admin_conn:
        for table in ALL_TENANT_TABLES:
            row = await (
                await admin_conn.execute(
                    sql.SQL("SELECT COUNT(*) FROM {} WHERE tenant_id = %s").format(
                        sql.Identifier(table)
                    ),
                    (seeded_two_tenants.tenant_b,),
                )
            ).fetchone()
            assert row is not None
            assert row[0] >= 1, f"Tenant B row missing in {table}"


async def test_insert_with_foreign_tenant_id_rejected_by_with_check(
    app_pool: AsyncConnectionPool[AsyncConnection],
    seeded_two_tenants: SeededTenants,
) -> None:
    """INSERT with Tenant B's `tenant_id` inside `tenant_tx(pool, tenant_a)` fails WITH CHECK."""
    async with tenant_tx(app_pool, seeded_two_tenants.tenant_a) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute(
                "INSERT INTO departments (id, tenant_id, name) VALUES (%s, %s, 'Spoofed Dept')",
                (uuid4(), seeded_two_tenants.tenant_b),
            )

    async with tenant_tx(app_pool, seeded_two_tenants.tenant_a) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute(
                "INSERT INTO warehouses (id, tenant_id, name) VALUES (%s, %s, 'Spoofed WH')",
                (uuid4(), seeded_two_tenants.tenant_b),
            )

    async with tenant_tx(app_pool, seeded_two_tenants.tenant_a) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            await conn.execute(
                """
                INSERT INTO assortment (id, tenant_id, kind, name)
                VALUES (%s, %s, 'product', 'Spoofed')
                """,
                (uuid4(), seeded_two_tenants.tenant_b),
            )


async def test_tenant_tx_resets_context_after_commit_and_rollback(
    seeded_two_tenants: SeededTenants,
) -> None:
    """Verify `SET LOCAL` resets `app.tenant_id` after transaction end (PgBouncer pooling)."""
    single_conn_pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=1)
    async with single_conn_pool:
        # 1. Commit under Tenant A
        async with tenant_tx(single_conn_pool, seeded_two_tenants.tenant_a) as conn:
            pid_row = await (await conn.execute("SELECT pg_backend_pid()")).fetchone()
            assert pid_row is not None
            pid_a = pid_row[0]

            setting_row = await (
                await conn.execute("SELECT current_setting('app.tenant_id', true)")
            ).fetchone()
            assert setting_row == (str(seeded_two_tenants.tenant_a),)

        # 2. Reuse the exact same backend connection without tenant_tx -> context MUST be cleared
        async with single_conn_pool.connection() as conn:
            pid_row = await (await conn.execute("SELECT pg_backend_pid()")).fetchone()
            assert pid_row == (pid_a,)

            setting_row = await (
                await conn.execute("SELECT current_setting('app.tenant_id', true)")
            ).fetchone()
            assert setting_row is not None
            assert setting_row[0] in (None, "")

            count_row = await (await conn.execute("SELECT COUNT(*) FROM departments")).fetchone()
            assert count_row == (0,)

        # 3. Rollback under Tenant B -> context MUST still be cleared on reuse
        async def _rollback_tenant_b() -> None:
            async with tenant_tx(single_conn_pool, seeded_two_tenants.tenant_b) as conn:
                count_b = await (await conn.execute("SELECT COUNT(*) FROM departments")).fetchone()
                assert count_b == (1,)
                raise RuntimeError("force rollback")

        with pytest.raises(RuntimeError, match="force rollback"):
            await _rollback_tenant_b()

        async with single_conn_pool.connection() as conn:
            pid_row = await (await conn.execute("SELECT pg_backend_pid()")).fetchone()
            assert pid_row == (pid_a,)

            setting_row = await (
                await conn.execute("SELECT current_setting('app.tenant_id', true)")
            ).fetchone()
            assert setting_row is not None
            assert setting_row[0] in (None, "")

            count_row = await (await conn.execute("SELECT COUNT(*) FROM departments")).fetchone()
            assert count_row == (0,)


async def test_all_schema_tenant_tables_have_force_rls_and_zero_rows_without_context(
    admin_pool: AsyncConnectionPool[AsyncConnection],
    app_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """Dynamically verify FORCE RLS, NULLIF policy, and 0-row access for ALL tenant tables."""
    async with admin_pool.connection() as conn:
        tenant_tables = await (
            await conn.execute(
                """
                SELECT
                    c.relname,
                    c.relrowsecurity,
                    c.relforcerowsecurity
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN information_schema.columns col
                  ON col.table_schema = n.nspname
                 AND col.table_name = c.relname
                 AND col.column_name = 'tenant_id'
                WHERE n.nspname = 'public'
                  AND c.relkind IN ('r', 'p')
                  AND NOT c.relispartition
                ORDER BY c.relname
                """
            )
        ).fetchall()

        assert len(tenant_tables) >= 45, (
            f"Expected >= 45 tenant tables in public schema, found {len(tenant_tables)}"
        )

        policies = await (
            await conn.execute(
                """
                SELECT tablename, policyname, roles, qual, with_check
                FROM pg_policies
                WHERE schemaname = 'public'
                """
            )
        ).fetchall()

        partitions = await (
            await conn.execute(
                """
                SELECT
                    c.relname,
                    has_table_privilege('bormosklad_app', c.oid, 'SELECT'),
                    has_table_privilege('bormosklad_app', c.oid, 'INSERT'),
                    has_table_privilege('bormosklad_app', c.oid, 'UPDATE'),
                    has_table_privilege('bormosklad_app', c.oid, 'DELETE')
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relispartition = TRUE
                ORDER BY c.relname
                """
            )
        ).fetchall()

    policies_by_table: dict[str, list[tuple[str, list[str], str, str]]] = {}
    for tbl, pol_name, roles, qual, with_check in policies:
        policies_by_table.setdefault(str(tbl), []).append(
            (str(pol_name), [str(r) for r in roles], str(qual or ""), str(with_check or ""))
        )

    table_names: list[str] = []
    for raw_name, rls_enabled, force_rls in tenant_tables:
        tbl_name = str(raw_name)
        table_names.append(tbl_name)
        assert bool(rls_enabled), f"{tbl_name} missing ENABLE ROW LEVEL SECURITY"
        assert bool(force_rls), f"{tbl_name} missing FORCE ROW LEVEL SECURITY"

        tbl_policies = policies_by_table.get(tbl_name, [])
        assert tbl_policies, f"{tbl_name} has no RLS policy in pg_policies"
        assert any(
            ("bormosklad_app" in roles or "public" in roles) and "nullif" in qual.lower()
            for _name, roles, qual, _wc in tbl_policies
        ), f"{tbl_name} missing bormosklad_app RLS policy with NULLIF(...): {tbl_policies}"

    for part_name, can_sel, can_ins, can_upd, can_del in partitions:
        assert not can_sel, f"Partition {part_name} must not grant SELECT to bormosklad_app"
        assert not can_ins, f"Partition {part_name} must not grant INSERT to bormosklad_app"
        assert not can_upd, f"Partition {part_name} must not grant UPDATE to bormosklad_app"
        assert not can_del, f"Partition {part_name} must not grant DELETE to bormosklad_app"

    async with app_pool.connection() as app_conn:
        for tbl_name in table_names:
            row = await (
                await app_conn.execute(
                    sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(tbl_name))
                )
            ).fetchone()
            assert row is not None
            assert row[0] == 0, (
                f"Expected 0 rows without tenant context in {tbl_name}, got {row[0]}"
            )


async def test_t2_3_composite_cross_tenant_fks_block_foreign_uuids(
    app_pool: AsyncConnectionPool[AsyncConnection],
    admin_pool: AsyncConnectionPool[AsyncConnection],
) -> None:
    """Tenant A knowing Tenant B's UUIDs MUST hit ForeignKeyViolation on composite FKs."""
    t_a = uuid4()
    t_b = uuid4()
    wh_b = uuid4()
    org_b = uuid4()
    sku_b = uuid4()
    wh_a = uuid4()
    org_a = uuid4()
    sku_a = uuid4()
    chan_a = uuid4()
    chan_b = uuid4()

    async with admin_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO tenants (id, slug, name) VALUES (%s, %s, 'T23 A'), (%s, %s, 'T23 B')",
            (t_a, f"t23-a-{t_a.hex[:8]}", t_b, f"t23-b-{t_b.hex[:8]}"),
        )
        await conn.execute(
            "INSERT INTO warehouses (id, tenant_id, name) "
            "VALUES (%s, %s, 'WH A'), (%s, %s, 'WH B')",
            (wh_a, t_a, wh_b, t_b),
        )
        await conn.execute(
            "INSERT INTO organizations (id, tenant_id, name) "
            "VALUES (%s, %s, 'Org A'), (%s, %s, 'Org B')",
            (org_a, t_a, org_b, t_b),
        )
        await conn.execute(
            "INSERT INTO assortment (id, tenant_id, kind, name) "
            "VALUES (%s, %s, 'product', 'SKU A'), (%s, %s, 'product', 'SKU B')",
            (sku_a, t_a, sku_b, t_b),
        )
        await conn.execute(
            "INSERT INTO marketplace_channels (id, tenant_id, provider, name, warehouse_id) "
            "VALUES (%s, %s, 'ozon', 'Ch A', %s), (%s, %s, 'ozon', 'Ch B', %s)",
            (chan_a, t_a, wh_a, chan_b, t_b, wh_b),
        )

    try:
        async with tenant_tx(app_pool, t_a) as conn:
            # 1. document referencing Tenant B's warehouse_id
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO documents "
                        "(id, tenant_id, doc_type, doc_number, moment, "
                        "organization_id, warehouse_id) "
                        "VALUES (%s, %s, 'supply', 'X-WH', NOW(), %s, %s)",
                        (uuid4(), t_a, org_a, wh_b),
                    )
            # 2. document referencing Tenant B's organization_id
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO documents "
                        "(id, tenant_id, doc_type, doc_number, moment, "
                        "organization_id, warehouse_id) "
                        "VALUES (%s, %s, 'supply', 'X-ORG', NOW(), %s, %s)",
                        (uuid4(), t_a, org_b, wh_a),
                    )
            # 3. stock_balances referencing Tenant B's assortment_id
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO stock_balances (tenant_id, warehouse_id, assortment_id) "
                        "VALUES (%s, %s, %s)",
                        (t_a, wh_a, sku_b),
                    )
            # 4. stock_sync_state referencing Tenant B's channel_id
            with pytest.raises(psycopg.errors.ForeignKeyViolation):
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO stock_sync_state "
                        "(tenant_id, channel_id, warehouse_id, assortment_id, external_sku) "
                        "VALUES (%s, %s, %s, %s, 'EXT-1')",
                        (t_a, chan_b, wh_a, sku_a),
                    )
    finally:
        async with admin_pool.connection() as conn, conn.transaction():
            for tbl in ("marketplace_channels", "assortment", "organizations", "warehouses"):
                await conn.execute(
                    sql.SQL("DELETE FROM {} WHERE tenant_id = ANY(%s)").format(sql.Identifier(tbl)),
                    ([t_a, t_b],),
                )
            await conn.execute("DELETE FROM tenants WHERE id = ANY(%s)", ([t_a, t_b],))
