"""Retail POS stores, shifts, and Fiscal API 1.0 receipts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import zipfile
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID  # noqa: TC003

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.db import tenant_tx
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from collections.abc import Sequence

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


class RetailStoreCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    warehouse_id: UUID
    organization_id: UUID
    allow_negative_stock: bool = True


class RetailStoreRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    warehouse_id: UUID
    organization_id: UUID
    allow_negative_stock: bool
    archived: bool


class RetailShiftRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    retail_store_id: UUID
    cashier_id: UUID | None
    opened_at: datetime
    closed_at: datetime | None
    opening_cash_minor: MinorMoney
    closing_cash_minor: MinorMoney | None
    status: Literal["OPEN", "CLOSED"]
    sync_id: UUID | None


class FiscalReceiptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    retail_shift_id: UUID
    document_id: UUID | None
    receipt_type: Literal["SELL", "RETURN", "CASH_IN", "CASH_OUT"]
    total_minor: MinorMoney
    fiscal_doc_sign: str | None
    fn_number: str | None
    kkt_reg_number: str | None
    fiscal_doc_number: int | None
    receipt_zip_b64: str | None
    marking_check_result: dict[str, Any]
    created_at: datetime


def build_fiscal_signature(account_id: str, payload_bytes: bytes, secret: str) -> str:
    """Compute Fiscal API 1.0 `X-Lognex-Fiscal-Signature` header."""
    mac = hmac.new(
        secret.encode("utf-8"), account_id.encode("utf-8") + payload_bytes, hashlib.sha256
    )
    return base64.b64encode(mac.digest()).decode("ascii")


def encode_receipt_zip_b64(receipt_text: str) -> str:
    """Compress printable receipt text into ZIP+base64 per Fiscal API 1.0."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("receipt.txt", receipt_text.encode("utf-8"))
    return base64.b64encode(buf.getvalue()).decode("ascii")


async def list_retail_stores(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    allowed_warehouse_ids: Sequence[UUID] | None = None,
) -> list[RetailStoreRead]:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        if allowed_warehouse_ids is not None:
            await cur.execute(
                """
                SELECT * FROM retail_stores
                WHERE tenant_id = %s AND archived = FALSE AND warehouse_id = ANY(%s)
                ORDER BY name ASC
                """,
                (tenant_id, list(allowed_warehouse_ids)),
            )
        else:
            await cur.execute(
                """
                SELECT * FROM retail_stores
                WHERE tenant_id = %s AND archived = FALSE
                ORDER BY name ASC
                """,
                (tenant_id,),
            )
        rows = await cur.fetchall()
    return [RetailStoreRead.model_validate(r) for r in rows]


async def list_retail_shifts(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    retail_store_id: UUID | None = None,
    allowed_warehouse_ids: Sequence[UUID] | None = None,
) -> list[RetailShiftRead]:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT rs.*
            FROM retail_shifts AS rs
            JOIN retail_stores AS st
              ON st.tenant_id = rs.tenant_id AND st.id = rs.retail_store_id
            WHERE rs.tenant_id = %s
              AND (%s::uuid IS NULL OR rs.retail_store_id = %s)
              AND (%s::uuid[] IS NULL OR st.warehouse_id = ANY(%s))
            ORDER BY rs.opened_at DESC
            """,
            (
                tenant_id,
                retail_store_id,
                retail_store_id,
                list(allowed_warehouse_ids) if allowed_warehouse_ids is not None else None,
                list(allowed_warehouse_ids) if allowed_warehouse_ids is not None else [],
            ),
        )
        rows = await cur.fetchall()
    return [RetailShiftRead.model_validate(r) for r in rows]


async def create_retail_store(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: RetailStoreCreate,
) -> RetailStoreRead:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            INSERT INTO retail_stores (
                id, tenant_id, name, warehouse_id, organization_id, allow_negative_stock
            ) VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                uuid7(),
                tenant_id,
                payload.name,
                payload.warehouse_id,
                payload.organization_id,
                payload.allow_negative_stock,
            ),
        )
        row = await cur.fetchone()
    assert row is not None
    return RetailStoreRead.model_validate(row)


async def open_retail_shift(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    retail_store_id: UUID,
    cashier_id: UUID | None = None,
    opening_cash_minor: MinorMoney | None = None,
    sync_id: UUID | None = None,
) -> RetailShiftRead:
    eff_opening = opening_cash_minor if opening_cash_minor is not None else MinorMoney(0)
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        if sync_id is not None:
            await cur.execute(
                "SELECT * FROM retail_shifts WHERE tenant_id = %s AND sync_id = %s",
                (tenant_id, sync_id),
            )
            existing = await cur.fetchone()
            if existing is not None:
                return RetailShiftRead.model_validate(existing)

        await cur.execute(
            """
            INSERT INTO retail_shifts (
                id, tenant_id, retail_store_id, cashier_id, opening_cash_minor, status, sync_id
            ) VALUES (%s, %s, %s, %s, %s, 'OPEN', %s)
            RETURNING *
            """,
            (uuid7(), tenant_id, retail_store_id, cashier_id, eff_opening, sync_id),
        )
        row = await cur.fetchone()
    assert row is not None
    return RetailShiftRead.model_validate(row)


async def close_retail_shift(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    shift_id: UUID,
    *,
    closing_cash_minor: MinorMoney,
) -> RetailShiftRead | None:
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            UPDATE retail_shifts
            SET status = 'CLOSED', closed_at = %s, closing_cash_minor = %s
            WHERE tenant_id = %s AND id = %s
            RETURNING *
            """,
            (datetime.now(UTC), closing_cash_minor, tenant_id, shift_id),
        )
        row = await cur.fetchone()
    return RetailShiftRead.model_validate(row) if row is not None else None


class RetailShiftContext(BaseModel):
    shift_id: UUID
    retail_store_id: UUID
    warehouse_id: UUID
    organization_id: UUID
    allow_negative_stock: bool


async def require_open_shift_context(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    shift_id: UUID,
) -> RetailShiftContext:
    """Ensure retail_shift exists, is OPEN, and return its retail_store context."""
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT s.id AS shift_id, s.status, s.retail_store_id,
                   st.warehouse_id, st.organization_id, st.allow_negative_stock
            FROM retail_shifts AS s
            JOIN retail_stores AS st
              ON st.tenant_id = s.tenant_id AND st.id = s.retail_store_id
            WHERE s.tenant_id = %s AND s.id = %s
            """,
            (tenant_id, shift_id),
        )
        row = await cur.fetchone()
    if row is None or str(row["status"]) != "OPEN":
        raise BormoSkladError("Retail shift does not exist or is not OPEN", code=3050)
    return RetailShiftContext(
        shift_id=row["shift_id"],
        retail_store_id=row["retail_store_id"],
        warehouse_id=row["warehouse_id"],
        organization_id=row["organization_id"],
        allow_negative_stock=bool(row["allow_negative_stock"]),
    )


async def require_open_shift(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    shift_id: UUID,
) -> None:
    """Ensure retail_shift exists for tenant and has status == 'OPEN'."""
    await require_open_shift_context(pool, tenant_id, shift_id)


async def record_fiscal_receipt_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    *,
    retail_shift_id: UUID,
    document_id: UUID | None,
    receipt_type: Literal["SELL", "RETURN", "CASH_IN", "CASH_OUT"],
    total_minor: MinorMoney,
    fn_number: str = "9999078900001234",
    kkt_reg_number: str = "0000000001000001",
    fiscal_doc_number: int | None = None,
    fiscal_doc_sign: str | None = None,
    receipt_zip_b64: str | None = None,
    marking_check_result: dict[str, Any] | None = None,
) -> FiscalReceiptRead:
    """Record a fiscal receipt inside an existing `tenant_tx`."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT status FROM retail_shifts WHERE tenant_id = %s AND id = %s FOR UPDATE",
            (tenant_id, retail_shift_id),
        )
        shift_row = await cur.fetchone()
        if shift_row is None or str(shift_row["status"]) != "OPEN":
            raise BormoSkladError("Retail shift does not exist or is not OPEN", code=3050)

        if document_id is not None:
            await cur.execute(
                """
                SELECT * FROM fiscal_receipts
                WHERE tenant_id = %s AND document_id = %s
                LIMIT 1
                """,
                (tenant_id, document_id),
            )
            existing = await cur.fetchone()
            if existing is not None:
                return FiscalReceiptRead.model_validate(existing)

        if fiscal_doc_number is None:
            await cur.execute(
                """
                SELECT COALESCE(MAX(fiscal_doc_number), 0) + 1 AS next_fd
                FROM fiscal_receipts
                WHERE tenant_id = %s AND retail_shift_id = %s
                """,
                (tenant_id, retail_shift_id),
            )
            fd_row = await cur.fetchone()
            eff_fd = int(fd_row["next_fd"]) if fd_row is not None else 1
        else:
            eff_fd = fiscal_doc_number

        sign = (
            fiscal_doc_sign
            or hashlib.sha256(f"{fn_number}:{eff_fd}:{total_minor}".encode()).hexdigest()[:10]
        )
        zip_b64 = receipt_zip_b64 or encode_receipt_zip_b64(
            f"BormoSklad Fiscal Receipt\nType: {receipt_type}\n"
            f"Total minor: {total_minor}\nFD: {eff_fd}\nFP: {sign}\n"
        )

        await cur.execute(
            """
            INSERT INTO fiscal_receipts (
                id, tenant_id, retail_shift_id, document_id, receipt_type,
                total_minor, fiscal_doc_sign, fn_number, kkt_reg_number,
                fiscal_doc_number, receipt_zip_b64, marking_check_result
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING *
            """,
            (
                uuid7(),
                tenant_id,
                retail_shift_id,
                document_id,
                receipt_type,
                total_minor,
                sign,
                fn_number,
                kkt_reg_number,
                eff_fd,
                zip_b64,
                Jsonb(marking_check_result or {}),
            ),
        )
        row = await cur.fetchone()
    assert row is not None
    return FiscalReceiptRead.model_validate(row)


async def record_fiscal_receipt(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    retail_shift_id: UUID,
    document_id: UUID | None,
    receipt_type: Literal["SELL", "RETURN", "CASH_IN", "CASH_OUT"],
    total_minor: MinorMoney,
    fn_number: str = "9999078900001234",
    kkt_reg_number: str = "0000000001000001",
    fiscal_doc_number: int | None = None,
    fiscal_doc_sign: str | None = None,
    receipt_zip_b64: str | None = None,
    marking_check_result: dict[str, Any] | None = None,
) -> FiscalReceiptRead:
    async with tenant_tx(pool, tenant_id) as conn:
        return await record_fiscal_receipt_in_tx(
            conn,
            tenant_id,
            retail_shift_id=retail_shift_id,
            document_id=document_id,
            receipt_type=receipt_type,
            total_minor=total_minor,
            fn_number=fn_number,
            kkt_reg_number=kkt_reg_number,
            fiscal_doc_number=fiscal_doc_number,
            fiscal_doc_sign=fiscal_doc_sign,
            receipt_zip_b64=receipt_zip_b64,
            marking_check_result=marking_check_result,
        )
