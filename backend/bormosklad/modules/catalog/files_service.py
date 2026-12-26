"""Attachment service for product images and document files (`entity_files` + BlobStorage)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID  # noqa: TC003

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.config import get_settings
from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.tables import entity_files_table

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

MAX_FILE_BYTES = 10 * 1024 * 1024
FileKind = Literal["image", "file"]


class BlobStorage(Protocol):
    def put(self, key: str, data: bytes) -> None: ...
    def get(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


class LocalFsBlobStorage:
    """Safe local-filesystem BlobStorage rooted at `base_dir`."""

    def __init__(self, base_dir: str | Path) -> None:
        self.root = Path(base_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _safe_path(self, key: str) -> Path:
        target = (self.root / key).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("Invalid blob storage key")
        return target

    def put(self, key: str, data: bytes) -> None:
        target = self._safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._safe_path(key).read_bytes()

    def delete(self, key: str) -> None:
        target = self._safe_path(key)
        if target.is_file():
            target.unlink()


def _get_blob_storage() -> BlobStorage | None:
    blob_dir = get_settings().blob_dir.strip()
    if not blob_dir:
        return None
    return LocalFsBlobStorage(blob_dir)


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


def _resolve_raw_bytes(row: dict[str, object]) -> bytes:
    storage_key = row.get("storage_key")
    if isinstance(storage_key, str) and storage_key:
        store = _get_blob_storage()
        if store is not None:
            return store.get(storage_key)
    raw_bytes = row.get("content_bytes")
    if isinstance(raw_bytes, bytes | bytearray):
        return bytes(raw_bytes)
    if isinstance(raw_bytes, memoryview):
        return raw_bytes.tobytes()
    b64 = row.get("content_b64")
    if isinstance(b64, str) and b64:
        return base64.b64decode(b64)
    return b""


async def _resolve_raw_bytes_async(row: dict[str, object]) -> bytes:
    return await asyncio.to_thread(_resolve_raw_bytes, row)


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

    store = _get_blob_storage()
    storage_key: str | None = None
    content_bytes: bytes | None = None
    if store is not None:
        storage_key = f"{tenant_id}/{entity_type}/{fid}"
        await asyncio.to_thread(store.put, storage_key, raw)
    else:
        content_bytes = raw

    try:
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
                    content_b64="",
                    content_bytes=content_bytes,
                    storage_key=storage_key,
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
    except Exception:
        if store is not None and storage_key is not None:
            await asyncio.to_thread(store.delete, storage_key)
        raise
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
    if row is None:
        return None
    raw = await _resolve_raw_bytes_async(row)
    b64 = row.get("content_b64") or base64.b64encode(raw).decode("ascii")
    out = dict(row)
    out["content_b64"] = b64
    return EntityFileRead.model_validate(out)


async def get_entity_file_bytes(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    file_id: UUID,
) -> tuple[EntityFileMeta, bytes] | None:
    """Return file metadata and raw decoded bytes without base64 bloat."""
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(entity_files_table).where(
            entity_files_table.c.tenant_id == tenant_id,
            entity_files_table.c.id == file_id,
        )
        row = await fetch_one_sa(conn, stmt)
    if row is None:
        return None
    raw = await _resolve_raw_bytes_async(row)
    return EntityFileMeta.model_validate(row), raw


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
            RETURNING storage_key
            """,
            (tenant_id, entity_type, entity_id, file_id),
        )
        row = await cur.fetchone()
    if row is not None and row[0]:
        store = _get_blob_storage()
        if store is not None:
            await asyncio.to_thread(store.delete, str(row[0]))
    return row is not None
