"""Service layer for document CRUD, states, and overhead allocation."""

from __future__ import annotations

from typing import TYPE_CHECKING

import bormosklad_core

from bormosklad.core.db import tenant_tx
from bormosklad.modules.docs import repository

if TYPE_CHECKING:
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

    from bormosklad.modules.docs.schemas import (
        DocumentRead,
        DocumentStateCreate,
        DocumentStateRead,
    )


def allocate_overhead(
    overhead_minor: int,
    weights: list[int],
) -> list[int]:
    """Allocate document overhead across lines via Rust Largest Remainder Method."""
    if not weights or overhead_minor == 0:
        return [0] * len(weights)
    if sum(weights) == 0:
        # Fallback to equal weights if all line prices/weights/volumes are 0.
        weights = [1] * len(weights)
    return bormosklad_core.allocate_overhead_largest_remainder(overhead_minor, weights)


async def get_document(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    document_id: UUID,
) -> DocumentRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.get_document_by_id(conn, tenant_id, document_id)


async def list_documents(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    doc_type: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[DocumentRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.list_documents(
            conn,
            tenant_id,
            doc_type=doc_type,
            limit=limit,
            offset=offset,
        )


async def create_document_state(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: DocumentStateCreate,
) -> DocumentStateRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.insert_document_state(conn, tenant_id, payload)


async def list_document_states(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    doc_type: str | None = None,
) -> list[DocumentStateRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        return await repository.list_document_states(conn, tenant_id, doc_type=doc_type)


async def get_document_by_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    document_id: UUID,
) -> DocumentRead | None:
    """Fetch a document inside an active tenant-scoped transaction."""
    return await repository.get_document_by_id(conn, tenant_id, document_id)


async def get_document_by_sync_id(
    conn: AsyncConnection,
    tenant_id: UUID,
    doc_type: str,
    sync_id: UUID,
) -> DocumentRead | None:
    """Fetch a document by sync_id inside an active tenant-scoped transaction."""
    return await repository.get_document_by_sync_id(conn, tenant_id, doc_type, sync_id)
