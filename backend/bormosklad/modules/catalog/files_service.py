"""Attachment service for product images and document files (`entity_files` table)."""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID  # noqa: TC003

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.tables import entity_files_table

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

MAX_FILE_BYTES = 10 * 1024 * 1024
FileKind = Literal["image", "file"]


class EntityFileCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(default="application/octet-stream", min_length=1, max_length=128)
    content_b64: str = Field(min_length=1)
    kind: FileKind = "file"


class EntityFileMeta(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    entity_type: str
    entity_id: UUID
    kind: FileKind
    filename: str
    content_type: str
    size_bytes: int
    sha256_hex: str
    created_at: datetime


class EntityFileRead(EntityFileMeta):
    content_b64: str


async def save_entity_file(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    entity_type: str,
    entity_id: UUID,
    payload: EntityFileCreate,
) -> EntityFileMeta:
    try:
        raw = base64.b64decode(payload.content_b64, validate=True)
    except ValueError as exc:
        raise ValueError("Invalid base64 file content") from exc
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError(f"File exceeds maximum size of {MAX_FILE_BYTES} bytes")

    sha256_hex = hashlib.sha256(raw).hexdigest()
    fid = uuid7()
    now = datetime.now(UTC)

    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(entity_files_table)
            .values(
                id=fid,
                tenant_id=tenant_id,
                entity_type=entity_type,
                entity_id=entity_id,
                kind=payload.kind,
                filename=payload.filename,
                content_type=payload.content_type,
                size_bytes=len(raw),
                sha256_hex=sha256_hex,
                content_b64=payload.content_b64,
                created_at=now,
            )
            .returning(
                entity_files_table.c.id,
                entity_files_table.c.tenant_id,
                entity_files_table.c.entity_type,
                entity_files_table.c.entity_id,
                entity_files_table.c.kind,
                entity_files_table.c.filename,
                entity_files_table.c.content_type,
                entity_files_table.c.size_bytes,
                entity_files_table.c.sha256_hex,
                entity_files_table.c.created_at,
            )
        )
        row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return EntityFileMeta.model_validate(row)


async def list_entity_files(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    entity_type: str,
    entity_id: UUID,
    kind: FileKind | None = None,
) -> list[EntityFileMeta]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(
            entity_files_table.c.id,
            entity_files_table.c.tenant_id,
            entity_files_table.c.entity_type,
            entity_files_table.c.entity_id,
            entity_files_table.c.kind,
            entity_files_table.c.filename,
            entity_files_table.c.content_type,
            entity_files_table.c.size_bytes,
            entity_files_table.c.sha256_hex,
            entity_files_table.c.created_at,
        ).where(
            entity_files_table.c.tenant_id == tenant_id,
            entity_files_table.c.entity_type == entity_type,
            entity_files_table.c.entity_id == entity_id,
        )
        if kind is not None:
            stmt = stmt.where(entity_files_table.c.kind == kind)
        stmt = stmt.order_by(entity_files_table.c.created_at.desc())
        rows = await fetch_all_sa(conn, stmt)
    return [EntityFileMeta.model_validate(r) for r in rows]


async def get_entity_file(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    file_id: UUID,
) -> EntityFileRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(entity_files_table).where(
            entity_files_table.c.tenant_id == tenant_id,
            entity_files_table.c.id == file_id,
        )
        row = await fetch_one_sa(conn, stmt)
    return EntityFileRead.model_validate(row) if row else None


async def delete_entity_file(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    entity_type: str,
    entity_id: UUID,
    file_id: UUID,
) -> bool:
    async with tenant_tx(pool, tenant_id) as conn:
        cur = await conn.execute(
            """
            DELETE FROM entity_files
            WHERE tenant_id = %s
              AND entity_type = %s
              AND entity_id = %s
              AND id = %s
            """,
            (tenant_id, entity_type, entity_id, file_id),
        )
        return cur.rowcount > 0
