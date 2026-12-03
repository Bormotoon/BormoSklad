"""Repository for folders, price types, counterparties, orgs, contracts, projects."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from psycopg.types.json import Jsonb

from bormosklad.core.db import fetch_all_sa, fetch_one_sa
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.schemas import (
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
)
from bormosklad.modules.catalog.tables import (
    contracts_table,
    counterparties_table,
    organizations_table,
    price_types_table,
    product_folders_table,
    projects_table,
)

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection


async def insert_product_folder(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: ProductFolderCreate,
) -> ProductFolderRead:
    stmt = (
        sa.insert(product_folders_table)
        .values(
            id=uuid7(),
            tenant_id=tenant_id,
            parent_id=payload.parent_id,
            name=payload.name,
            code=payload.code,
            external_code=payload.external_code,
            archived=payload.archived,
            updated_at=datetime.now(UTC),
        )
        .returning(*product_folders_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return ProductFolderRead.model_validate(row)


async def list_product_folders(
    conn: AsyncConnection,
    tenant_id: UUID,
) -> list[ProductFolderRead]:
    stmt = (
        sa.select(product_folders_table)
        .where(product_folders_table.c.tenant_id == tenant_id)
        .order_by(product_folders_table.c.id)
    )
    return [ProductFolderRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]


async def insert_price_type(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: PriceTypeCreate,
) -> PriceTypeRead:
    stmt = (
        sa.insert(price_types_table)
        .values(
            id=uuid7(),
            tenant_id=tenant_id,
            name=payload.name,
            external_code=payload.external_code,
        )
        .returning(*price_types_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return PriceTypeRead.model_validate(row)


async def list_price_types(conn: AsyncConnection, tenant_id: UUID) -> list[PriceTypeRead]:
    stmt = (
        sa.select(price_types_table)
        .where(price_types_table.c.tenant_id == tenant_id)
        .order_by(price_types_table.c.id)
    )
    return [PriceTypeRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]


async def insert_counterparty(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: CounterpartyCreate,
) -> CounterpartyRead:
    if payload.sync_id is not None:
        existing_stmt = sa.select(counterparties_table).where(
            counterparties_table.c.tenant_id == tenant_id,
            counterparties_table.c.sync_id == payload.sync_id,
        )
        existing = await fetch_one_sa(conn, existing_stmt)
        if existing is not None:
            return CounterpartyRead.model_validate(existing)

    stmt = (
        sa.insert(counterparties_table)
        .values(
            id=uuid7(),
            tenant_id=tenant_id,
            name=payload.name,
            company_type=payload.company_type,
            inn=payload.inn,
            kpp=payload.kpp,
            ogrn=payload.ogrn,
            email=payload.email,
            phone=payload.phone,
            legal_address=payload.legal_address,
            actual_address=payload.actual_address,
            code=payload.code,
            external_code=payload.external_code,
            sync_id=payload.sync_id,
            attributes_json=Jsonb(payload.attributes_json),
            owner_id=payload.owner_id,
            department_id=payload.department_id,
            shared=payload.shared,
            archived=payload.archived,
            updated_at=datetime.now(UTC),
        )
        .returning(*counterparties_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return CounterpartyRead.model_validate(row)


async def get_counterparty_by_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    counterparty_id: UUID,
) -> CounterpartyRead | None:
    stmt = sa.select(counterparties_table).where(
        counterparties_table.c.tenant_id == tenant_id,
        counterparties_table.c.id == counterparty_id,
    )
    row = await fetch_one_sa(conn, stmt)
    return CounterpartyRead.model_validate(row) if row is not None else None


async def list_counterparties(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    limit: int = 100,
    offset: int = 0,
) -> list[CounterpartyRead]:
    stmt = (
        sa.select(counterparties_table)
        .where(
            counterparties_table.c.tenant_id == tenant_id,
            counterparties_table.c.archived.is_(False),
        )
        .order_by(counterparties_table.c.id)
        .limit(limit)
        .offset(offset)
    )
    return [CounterpartyRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]


async def update_counterparty(
    conn: AsyncConnection,
    tenant_id: UUID,
    counterparty_id: UUID,
    payload: CounterpartyUpdate,
) -> CounterpartyRead | None:
    values: dict[str, Any] = {}
    for field in payload.model_fields_set:
        val = getattr(payload, field)
        if field == "attributes_json" and val is not None:
            values[field] = Jsonb(val)
        else:
            values[field] = val
    if not values:
        return await get_counterparty_by_id(conn, tenant_id, counterparty_id)

    values["updated_at"] = datetime.now(UTC)
    stmt = (
        sa.update(counterparties_table)
        .where(
            counterparties_table.c.tenant_id == tenant_id,
            counterparties_table.c.id == counterparty_id,
        )
        .values(**values)
        .returning(*counterparties_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    return CounterpartyRead.model_validate(row) if row is not None else None


async def insert_organization(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: OrganizationCreate,
) -> OrganizationRead:
    if payload.sync_id is not None:
        existing_stmt = sa.select(organizations_table).where(
            organizations_table.c.tenant_id == tenant_id,
            organizations_table.c.sync_id == payload.sync_id,
        )
        existing = await fetch_one_sa(conn, existing_stmt)
        if existing is not None:
            return OrganizationRead.model_validate(existing)

    stmt = (
        sa.insert(organizations_table)
        .values(
            id=uuid7(),
            tenant_id=tenant_id,
            name=payload.name,
            legal_title=payload.legal_title,
            inn=payload.inn,
            kpp=payload.kpp,
            ogrn=payload.ogrn,
            legal_address=payload.legal_address,
            email=payload.email,
            phone=payload.phone,
            code=payload.code,
            external_code=payload.external_code,
            sync_id=payload.sync_id,
            archived=payload.archived,
            updated_at=datetime.now(UTC),
        )
        .returning(*organizations_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return OrganizationRead.model_validate(row)


async def get_organization_by_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    organization_id: UUID,
) -> OrganizationRead | None:
    stmt = sa.select(organizations_table).where(
        organizations_table.c.tenant_id == tenant_id,
        organizations_table.c.id == organization_id,
    )
    row = await fetch_one_sa(conn, stmt)
    return OrganizationRead.model_validate(row) if row is not None else None


async def list_organizations(conn: AsyncConnection, tenant_id: UUID) -> list[OrganizationRead]:
    stmt = (
        sa.select(organizations_table)
        .where(
            organizations_table.c.tenant_id == tenant_id,
            organizations_table.c.archived.is_(False),
        )
        .order_by(organizations_table.c.id)
    )
    return [OrganizationRead.model_validate(r) for r in await fetch_all_sa(conn, stmt)]


async def insert_contract(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: ContractCreate,
) -> ContractRead:
    if payload.sync_id is not None:
        existing_stmt = sa.select(contracts_table).where(
            contracts_table.c.tenant_id == tenant_id,
            contracts_table.c.sync_id == payload.sync_id,
        )
        existing = await fetch_one_sa(conn, existing_stmt)
        if existing is not None:
            return ContractRead.model_validate(existing)

    now = datetime.now(UTC)
    stmt = (
        sa.insert(contracts_table)
        .values(
            id=uuid7(),
            tenant_id=tenant_id,
            name=payload.name,
            code=payload.code,
            contract_type=payload.contract_type,
            organization_id=payload.organization_id,
            counterparty_id=payload.counterparty_id,
            moment=payload.moment or now,
            sum_minor=payload.sum_minor,
            sync_id=payload.sync_id,
            archived=payload.archived,
            updated_at=now,
        )
        .returning(*contracts_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return ContractRead.model_validate(row)


async def insert_project(
    conn: AsyncConnection,
    tenant_id: UUID,
    payload: ProjectCreate,
) -> ProjectRead:
    stmt = (
        sa.insert(projects_table)
        .values(
            id=uuid7(),
            tenant_id=tenant_id,
            name=payload.name,
            code=payload.code,
            description=payload.description,
            archived=payload.archived,
            updated_at=datetime.now(UTC),
        )
        .returning(*projects_table.c)
    )
    row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return ProjectRead.model_validate(row)
