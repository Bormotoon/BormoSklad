"""Service layer for catalog (warehouses and assortment)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bormosklad.core.db import tenant_tx
from bormosklad.modules.catalog import entities_repo, repository

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from bormosklad.modules.catalog.schemas import (
        AssortmentCreate,
        AssortmentRead,
        AssortmentUpdate,
        BundleComponentInput,
        BundleComponentRead,
        ContractCreate,
        ContractRead,
        CounterpartyCreate,
        CounterpartyRead,
        CounterpartyUpdate,
        OrganizationCreate,
        OrganizationRead,
        PriceTypeCreate,
        PriceTypeRead,
        ProductFolderCreate,
        ProductFolderRead,
        ProjectCreate,
        ProjectRead,
        WarehouseCreate,
        WarehouseRead,
        WarehouseUpdate,
    )


async def create_warehouse_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: WarehouseCreate,
) -> WarehouseRead:
    return await repository.insert_warehouse(conn, tenant_id, payload)


async def create_warehouse(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: WarehouseCreate,
) -> WarehouseRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await create_warehouse_in_tx(conn, tenant_id, payload)


async def get_warehouse(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    warehouse_id: UUID,
) -> WarehouseRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.get_warehouse_by_id(conn, tenant_id, warehouse_id)


async def list_warehouses(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    include_archived: bool = False,
) -> list[WarehouseRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.list_warehouses(
            conn,
            tenant_id,
            include_archived=include_archived,
        )


async def update_warehouse_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    warehouse_id: UUID,
    payload: WarehouseUpdate,
) -> WarehouseRead | None:
    return await repository.update_warehouse(conn, tenant_id, warehouse_id, payload)


async def update_warehouse(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    warehouse_id: UUID,
    payload: WarehouseUpdate,
) -> WarehouseRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await update_warehouse_in_tx(conn, tenant_id, warehouse_id, payload)


async def create_assortment_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: AssortmentCreate,
) -> AssortmentRead:
    return await repository.insert_assortment(conn, tenant_id, payload)


async def create_assortment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: AssortmentCreate,
) -> AssortmentRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await create_assortment_in_tx(conn, tenant_id, payload)


async def get_assortment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    assortment_id: UUID,
) -> AssortmentRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.get_assortment_by_id(conn, tenant_id, assortment_id)


async def list_assortment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    kind: str | None = None,
    include_archived: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> list[AssortmentRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.list_assortment(
            conn,
            tenant_id,
            kind=kind,
            include_archived=include_archived,
            limit=limit,
            offset=offset,
        )


async def update_assortment_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    assortment_id: UUID,
    payload: AssortmentUpdate,
) -> AssortmentRead | None:
    return await repository.update_assortment(conn, tenant_id, assortment_id, payload)


async def update_assortment(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    assortment_id: UUID,
    payload: AssortmentUpdate,
) -> AssortmentRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await update_assortment_in_tx(conn, tenant_id, assortment_id, payload)


async def find_assortment_by_barcode(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    barcode: str,
) -> list[AssortmentRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.find_assortment_by_barcode(conn, tenant_id, barcode)


async def set_bundle_components(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    bundle_id: UUID,
    components: list[BundleComponentInput],
) -> list[BundleComponentRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.set_bundle_components(conn, tenant_id, bundle_id, components)


async def get_bundle_components(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    bundle_id: UUID,
) -> list[BundleComponentRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.get_bundle_components(conn, tenant_id, bundle_id)


async def create_product_folder(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: ProductFolderCreate,
) -> ProductFolderRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await entities_repo.insert_product_folder(conn, tenant_id, payload)


async def list_product_folders(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> list[ProductFolderRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await entities_repo.list_product_folders(conn, tenant_id)


async def create_price_type(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: PriceTypeCreate,
) -> PriceTypeRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await entities_repo.insert_price_type(conn, tenant_id, payload)


async def list_price_types(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> list[PriceTypeRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await entities_repo.list_price_types(conn, tenant_id)


async def create_counterparty_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: CounterpartyCreate,
) -> CounterpartyRead:
    return await entities_repo.insert_counterparty(conn, tenant_id, payload)


async def create_counterparty(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: CounterpartyCreate,
) -> CounterpartyRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await create_counterparty_in_tx(conn, tenant_id, payload)


async def get_counterparty(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    counterparty_id: UUID,
) -> CounterpartyRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await entities_repo.get_counterparty_by_id(conn, tenant_id, counterparty_id)


async def list_counterparties(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    limit: int = 100,
    offset: int = 0,
) -> list[CounterpartyRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await entities_repo.list_counterparties(conn, tenant_id, limit=limit, offset=offset)


async def update_counterparty_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    counterparty_id: UUID,
    payload: CounterpartyUpdate,
) -> CounterpartyRead | None:
    return await entities_repo.update_counterparty(conn, tenant_id, counterparty_id, payload)


async def update_counterparty(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    counterparty_id: UUID,
    payload: CounterpartyUpdate,
) -> CounterpartyRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await update_counterparty_in_tx(conn, tenant_id, counterparty_id, payload)


async def create_organization_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: OrganizationCreate,
) -> OrganizationRead:
    return await entities_repo.insert_organization(conn, tenant_id, payload)


async def create_organization(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: OrganizationCreate,
) -> OrganizationRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await create_organization_in_tx(conn, tenant_id, payload)


async def get_organization(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    organization_id: UUID,
) -> OrganizationRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await entities_repo.get_organization_by_id(conn, tenant_id, organization_id)


async def list_organizations(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
) -> list[OrganizationRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await entities_repo.list_organizations(conn, tenant_id)


async def create_contract(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: ContractCreate,
) -> ContractRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await entities_repo.insert_contract(conn, tenant_id, payload)


async def create_project(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: ProjectCreate,
) -> ProjectRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await entities_repo.insert_project(conn, tenant_id, payload)
