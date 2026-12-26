"""Multicurrency directory (CBR FX sync), discounts engine, and bonus program transactions."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID  # noqa: TC003

import defusedxml.ElementTree as DefusedET
import sqlalchemy as sa
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.catalog.tables import (
    bonus_transactions_table,
    currencies_table,
    discounts_table,
)

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

DiscountType = Literal["accumulation", "personal", "special_price", "bonus_program"]
BonusTransactionType = Literal["EARNING", "SPENDING"]


class CurrencyCreate(BaseModel):
    code: str = Field(min_length=3, max_length=3)
    name: str = Field(min_length=1, max_length=128)
    full_name: str | None = Field(default=None, max_length=256)
    rate: Decimal = Field(default=Decimal("1.0"), gt=Decimal("0"))
    multiplicity: int = Field(default=1, gt=0)
    is_default: bool = False
    is_indirect: bool = False


class CurrencyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    full_name: str | None = Field(default=None, max_length=256)
    rate: Decimal | None = Field(default=None, gt=Decimal("0"))
    multiplicity: int | None = Field(default=None, gt=0)
    is_default: bool | None = None
    is_indirect: bool | None = None
    archived: bool | None = None


class CurrencyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    code: str
    name: str
    full_name: str | None
    rate: Decimal
    multiplicity: int
    is_default: bool
    is_indirect: bool
    archived: bool
    updated_at: datetime


class DiscountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=256)
    discount_type: DiscountType = "personal"
    discount_bps: int = Field(default=0, ge=0, le=10_000)
    levels_json: list[dict[str, Any]] = Field(default_factory=list)
    accrual_bps: int = Field(default=0, ge=0, le=10_000)
    max_pay_bps: int = Field(default=10_000, ge=0, le=10_000)
    active: bool = True


class DiscountRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    name: str
    discount_type: DiscountType
    discount_bps: int
    levels_json: list[dict[str, Any]]
    accrual_bps: int
    max_pay_bps: int
    active: bool
    created_at: datetime


class BonusTransactionCreate(BaseModel):
    counterparty_id: UUID
    bonus_program_id: UUID | None = None
    document_id: UUID | None = None
    transaction_type: BonusTransactionType = "EARNING"
    bonus_value_minor: MinorMoney = Field(ge=0)
    moment: datetime | None = None


class BonusTransactionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    counterparty_id: UUID
    bonus_program_id: UUID | None
    document_id: UUID | None
    transaction_type: BonusTransactionType
    bonus_value_minor: MinorMoney
    moment: datetime
    created_at: datetime


MAX_CBR_XML_BYTES = 5 * 1024 * 1024


def parse_cbr_daily_xml(xml_bytes: bytes) -> list[tuple[str, int, Decimal]]:
    """Parse Central Bank of Russia daily FX XML (`windows-1251` or `utf-8`) without floats."""
    if len(xml_bytes) > MAX_CBR_XML_BYTES:
        raise ValueError(f"CBR FX XML exceeds maximum allowed size ({MAX_CBR_XML_BYTES} bytes)")
    root = DefusedET.fromstring(xml_bytes)
    results: list[tuple[str, int, Decimal]] = []
    for valute in root.findall("Valute"):
        char_code_el = valute.find("CharCode")
        nominal_el = valute.find("Nominal")
        value_el = valute.find("Value")
        if char_code_el is None or nominal_el is None or value_el is None:
            continue
        char_code = (char_code_el.text or "").strip().upper()
        nominal_txt = (nominal_el.text or "1").strip()
        value_txt = (value_el.text or "").strip().replace(",", ".")
        if len(char_code) != 3 or not value_txt:
            continue
        nominal = int(nominal_txt)
        rate = Decimal(value_txt)
        if nominal > 0 and rate > 0:
            results.append((char_code, nominal, rate))
    return results


async def create_currency(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: CurrencyCreate,
) -> CurrencyRead:
    cid = uuid7()
    now = datetime.now(UTC)
    code = payload.code.strip().upper()
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(currencies_table)
            .values(
                id=cid,
                tenant_id=tenant_id,
                code=code,
                name=payload.name,
                full_name=payload.full_name,
                rate=payload.rate,
                multiplicity=payload.multiplicity,
                is_default=payload.is_default,
                is_indirect=payload.is_indirect,
                archived=False,
                updated_at=now,
            )
            .returning(*currencies_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return CurrencyRead.model_validate(row)


async def list_currencies(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    include_archived: bool = False,
) -> list[CurrencyRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(currencies_table).where(currencies_table.c.tenant_id == tenant_id)
        if not include_archived:
            stmt = stmt.where(currencies_table.c.archived.is_(False))
        stmt = stmt.order_by(currencies_table.c.code)
        rows = await fetch_all_sa(conn, stmt)
    return [CurrencyRead.model_validate(r) for r in rows]


async def get_currency(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    currency_id: UUID,
) -> CurrencyRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(currencies_table).where(
            currencies_table.c.tenant_id == tenant_id,
            currencies_table.c.id == currency_id,
        )
        row = await fetch_one_sa(conn, stmt)
    return CurrencyRead.model_validate(row) if row else None


async def update_currency(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    currency_id: UUID,
    payload: CurrencyUpdate,
) -> CurrencyRead | None:
    fields = payload.model_dump(include=payload.model_fields_set)
    if not fields:
        return await get_currency(pool, tenant_id, currency_id)
    fields["updated_at"] = datetime.now(UTC)
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.update(currencies_table)
            .where(
                currencies_table.c.tenant_id == tenant_id,
                currencies_table.c.id == currency_id,
            )
            .values(**fields)
            .returning(*currencies_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
    return CurrencyRead.model_validate(row) if row else None


async def sync_cbr_rates(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    xml_bytes: bytes,
) -> list[CurrencyRead]:
    """Upsert FX rates parsed from CBR daily XML into `currencies`."""
    parsed = parse_cbr_daily_xml(xml_bytes)
    if not parsed:
        return []
    now = datetime.now(UTC)
    updated: list[CurrencyRead] = []
    async with tenant_tx(pool, tenant_id) as conn:
        for code, nominal, rate in parsed:
            existing = await fetch_one_sa(
                conn,
                sa.select(currencies_table).where(
                    currencies_table.c.tenant_id == tenant_id,
                    currencies_table.c.code == code,
                ),
            )
            if existing is not None:
                row = await fetch_one_sa(
                    conn,
                    sa.update(currencies_table)
                    .where(
                        currencies_table.c.tenant_id == tenant_id,
                        currencies_table.c.id == existing["id"],
                    )
                    .values(rate=rate, multiplicity=nominal, updated_at=now)
                    .returning(*currencies_table.c),
                )
            else:
                row = await fetch_one_sa(
                    conn,
                    sa.insert(currencies_table)
                    .values(
                        id=uuid7(),
                        tenant_id=tenant_id,
                        code=code,
                        name=code,
                        full_name=None,
                        rate=rate,
                        multiplicity=nominal,
                        is_default=False,
                        is_indirect=False,
                        archived=False,
                        updated_at=now,
                    )
                    .returning(*currencies_table.c),
                )
            if row is not None:
                updated.append(CurrencyRead.model_validate(row))
    return updated


async def create_discount(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: DiscountCreate,
) -> DiscountRead:
    did = uuid7()
    now = datetime.now(UTC)
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(discounts_table)
            .values(
                id=did,
                tenant_id=tenant_id,
                name=payload.name,
                discount_type=payload.discount_type,
                discount_bps=payload.discount_bps,
                levels_json=Jsonb(payload.levels_json),
                accrual_bps=payload.accrual_bps,
                max_pay_bps=payload.max_pay_bps,
                active=payload.active,
                created_at=now,
            )
            .returning(*discounts_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return DiscountRead.model_validate(row)


async def list_discounts(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    discount_type: DiscountType | None = None,
) -> list[DiscountRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(discounts_table).where(discounts_table.c.tenant_id == tenant_id)
        if discount_type is not None:
            stmt = stmt.where(discounts_table.c.discount_type == discount_type)
        stmt = stmt.order_by(discounts_table.c.created_at.desc())
        rows = await fetch_all_sa(conn, stmt)
    return [DiscountRead.model_validate(r) for r in rows]


async def get_discount(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    discount_id: UUID,
) -> DiscountRead | None:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(discounts_table).where(
            discounts_table.c.tenant_id == tenant_id,
            discounts_table.c.id == discount_id,
        )
        row = await fetch_one_sa(conn, stmt)
    return DiscountRead.model_validate(row) if row else None


async def create_bonus_transaction(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: BonusTransactionCreate,
) -> BonusTransactionRead:
    bid = uuid7()
    now = datetime.now(UTC)
    moment = payload.moment or now
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(bonus_transactions_table)
            .values(
                id=bid,
                tenant_id=tenant_id,
                counterparty_id=payload.counterparty_id,
                bonus_program_id=payload.bonus_program_id,
                document_id=payload.document_id,
                transaction_type=payload.transaction_type,
                bonus_value_minor=int(payload.bonus_value_minor),
                moment=moment,
                created_at=now,
            )
            .returning(*bonus_transactions_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
    assert row is not None
    return BonusTransactionRead.model_validate(row)


async def list_bonus_transactions(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    *,
    counterparty_id: UUID | None = None,
) -> list[BonusTransactionRead]:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = sa.select(bonus_transactions_table).where(
            bonus_transactions_table.c.tenant_id == tenant_id
        )
        if counterparty_id is not None:
            stmt = stmt.where(bonus_transactions_table.c.counterparty_id == counterparty_id)
        stmt = stmt.order_by(bonus_transactions_table.c.moment.desc())
        rows = await fetch_all_sa(conn, stmt)
    return [BonusTransactionRead.model_validate(r) for r in rows]


async def get_counterparty_bonus_balance(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    counterparty_id: UUID,
) -> MinorMoney:
    async with tenant_tx(pool, tenant_id) as conn:
        cur = await conn.execute(
            """
            SELECT COALESCE(
                SUM(
                    CASE
                        WHEN transaction_type = 'EARNING' THEN bonus_value_minor
                        ELSE -bonus_value_minor
                    END
                ),
                0
            )
            FROM bonus_transactions
            WHERE tenant_id = %s AND counterparty_id = %s
            """,
            (tenant_id, counterparty_id),
        )
        row = await cur.fetchone()
    return MinorMoney(int(row[0])) if row else MinorMoney(0)


async def calculate_effective_discount_bps(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    counterparty_id: UUID | None,
    line_sum_minor: MinorMoney,
) -> int:
    """Compute effective discount in bps from personal and accumulation discounts."""
    best_bps = 0
    rows = await fetch_all_sa(
        conn,
        sa.select(discounts_table).where(
            discounts_table.c.tenant_id == tenant_id,
            discounts_table.c.active.is_(True),
            sa.or_(
                discounts_table.c.discount_type == "personal",
                discounts_table.c.discount_type == "accumulation",
            ),
        ),
    )

    cumulative_minor = int(line_sum_minor)
    if counterparty_id is not None:
        cur = await conn.execute(
            """
            SELECT COALESCE(SUM(sum_minor), 0)
            FROM documents
            WHERE tenant_id = %s
              AND counterparty_id = %s
              AND doc_type IN ('demand', 'retaildemand')
              AND applicable = TRUE
              AND deleted_at IS NULL
            """,
            (tenant_id, counterparty_id),
        )
        sum_row = await cur.fetchone()
        if sum_row is not None:
            cumulative_minor += int(sum_row[0])

    for r in rows:
        dtype = str(r["discount_type"])
        if dtype == "personal":
            best_bps = max(best_bps, int(r["discount_bps"]))
        elif dtype == "accumulation":
            levels = r["levels_json"]
            if isinstance(levels, list):
                for lvl in cast("list[dict[str, Any]]", levels):
                    threshold_raw = lvl.get("threshold_minor") or lvl.get("amount_minor") or 0
                    disc_raw = lvl.get("discount_bps") or 0
                    threshold = int(threshold_raw)
                    disc_bps = int(disc_raw)
                    if cumulative_minor >= threshold:
                        best_bps = max(best_bps, disc_bps)

    return max(0, min(10_000, best_bps))
