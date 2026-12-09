"""Dual-representation custom attributes (`attributes_json` + `entity_attribute_index`)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

import sqlalchemy as sa
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

from bormosklad.core.db import fetch_all_sa, fetch_one_sa, tenant_tx
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

AttrType = Literal["string", "long", "double", "time", "boolean", "customentity"]

metadata = sa.MetaData()

attribute_definitions_table = sa.Table(
    "attribute_definitions",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("tenant_id", sa.Uuid, nullable=False),
    sa.Column("entity_type", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("attr_type", sa.Text, nullable=False),
    sa.Column("custom_entity_type_id", sa.Uuid, nullable=True),
    sa.Column("is_indexed", sa.Boolean, nullable=False),
    sa.Column("required", sa.Boolean, nullable=False),
)

custom_entities_table = sa.Table(
    "custom_entities",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("tenant_id", sa.Uuid, nullable=False),
    sa.Column("entity_type_id", sa.Uuid, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("code", sa.Text, nullable=True),
    sa.Column("external_code", sa.Text, nullable=True),
    sa.Column("archived", sa.Boolean, nullable=False),
)


class AttributeDefinitionCreate(BaseModel):
    entity_type: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    attr_type: AttrType
    custom_entity_type_id: UUID | None = None
    is_indexed: bool = False
    required: bool = False


class AttributeDefinitionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    entity_type: str
    name: str
    attr_type: AttrType
    custom_entity_type_id: UUID | None
    is_indexed: bool
    required: bool


class CustomEntityCreate(BaseModel):
    entity_type_id: UUID
    name: str = Field(min_length=1, max_length=255)
    code: str | None = None
    external_code: str | None = None


class CustomEntityRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID
    entity_type_id: UUID
    name: str
    code: str | None
    external_code: str | None
    archived: bool


async def create_attribute_definition(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: AttributeDefinitionCreate,
) -> AttributeDefinitionRead:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(attribute_definitions_table)
            .values(
                id=uuid7(),
                tenant_id=tenant_id,
                entity_type=payload.entity_type,
                name=payload.name,
                attr_type=payload.attr_type,
                custom_entity_type_id=payload.custom_entity_type_id,
                is_indexed=payload.is_indexed,
                required=payload.required,
            )
            .returning(*attribute_definitions_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
        assert row is not None
        return AttributeDefinitionRead.model_validate(row)


async def create_custom_entity(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    payload: CustomEntityCreate,
) -> CustomEntityRead:
    async with tenant_tx(pool, tenant_id) as conn:
        stmt = (
            sa.insert(custom_entities_table)
            .values(
                id=uuid7(),
                tenant_id=tenant_id,
                entity_type_id=payload.entity_type_id,
                name=payload.name,
                code=payload.code,
                external_code=payload.external_code,
                archived=False,
            )
            .returning(*custom_entities_table.c)
        )
        row = await fetch_one_sa(conn, stmt)
        assert row is not None
        return CustomEntityRead.model_validate(row)


def _parse_strict_bool(raw_val: Any) -> bool:
    if isinstance(raw_val, bool):
        return raw_val
    if isinstance(raw_val, int) and raw_val in (0, 1):
        return bool(raw_val)
    if isinstance(raw_val, str):
        low = raw_val.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    raise BormoSkladError(f"Invalid boolean attribute value: {raw_val!r}", code=1030)


async def sync_entity_attributes(
    conn: AsyncConnection,
    *,
    tenant_id: UUID,
    entity_type: str,
    entity_id: UUID,
    attributes_json: dict[str, Any],
) -> None:
    """Sync `attributes_json` and `entity_attribute_index` for `is_indexed=TRUE` fields."""
    tbl_map = {
        "product": "assortment",
        "variant": "assortment",
        "bundle": "assortment",
        "service": "assortment",
        "consignment": "assortment",
        "assortment": "assortment",
        "counterparty": "counterparties",
        "document": "documents",
        "customerorder": "documents",
        "purchaseorder": "documents",
        "supply": "documents",
        "enter": "documents",
        "salesreturn": "documents",
        "demand": "documents",
        "loss": "documents",
        "purchasereturn": "documents",
        "move": "documents",
        "retaildemand": "documents",
        "retailsalesreturn": "documents",
        "processing": "documents",
        "inventory": "documents",
    }
    target_tbl = tbl_map.get(entity_type)
    if target_tbl == "assortment":
        await conn.execute(
            "UPDATE assortment SET attributes_json = %s, updated_at = NOW() "
            "WHERE tenant_id = %s AND id = %s",
            (Jsonb(attributes_json), tenant_id, entity_id),
        )
    elif target_tbl == "counterparties":
        await conn.execute(
            "UPDATE counterparties SET attributes_json = %s, updated_at = NOW() "
            "WHERE tenant_id = %s AND id = %s",
            (Jsonb(attributes_json), tenant_id, entity_id),
        )
    elif target_tbl == "documents":
        await conn.execute(
            "UPDATE documents SET attributes_json = %s, updated_at = NOW() "
            "WHERE tenant_id = %s AND id = %s",
            (Jsonb(attributes_json), tenant_id, entity_id),
        )

    await conn.execute(
        """
        DELETE FROM entity_attribute_index
        WHERE tenant_id = %s AND entity_type = %s AND entity_id = %s
        """,
        (tenant_id, entity_type, entity_id),
    )

    stmt = sa.select(attribute_definitions_table).where(
        attribute_definitions_table.c.tenant_id == tenant_id,
        attribute_definitions_table.c.entity_type == entity_type,
        attribute_definitions_table.c.is_indexed.is_(True),
    )
    defs = await fetch_all_sa(conn, stmt)
    if not defs:
        return

    attr_ids: list[UUID] = []
    val_texts: list[str | None] = []
    val_nums: list[Decimal | None] = []
    val_tss: list[datetime | None] = []
    val_bools: list[bool | None] = []
    val_refs: list[UUID | None] = []

    for d in defs:
        attr_id = d["id"]
        raw_val = attributes_json.get(str(attr_id))
        if raw_val is None:
            raw_val = attributes_json.get(d["name"])
        if raw_val is None:
            continue

        atype: str = d["attr_type"]
        val_text: str | None = None
        val_num: Decimal | None = None
        val_ts: datetime | None = None
        val_bool: bool | None = None
        val_ref: UUID | None = None

        try:
            if atype == "string":
                val_text = str(raw_val)
            elif atype in ("long", "double"):
                val_num = Decimal(str(raw_val))
            elif atype == "time":
                val_ts = (
                    raw_val
                    if isinstance(raw_val, datetime)
                    else datetime.fromisoformat(str(raw_val))
                )
            elif atype == "boolean":
                val_bool = _parse_strict_bool(raw_val)
            elif atype == "customentity":
                val_ref = raw_val if isinstance(raw_val, UUID) else UUID(str(raw_val))
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise BormoSkladError(
                f"Invalid value {raw_val!r} for attribute {d['name']!r} ({atype})",
                code=1030,
            ) from exc

        attr_ids.append(attr_id)
        val_texts.append(val_text)
        val_nums.append(val_num)
        val_tss.append(val_ts)
        val_bools.append(val_bool)
        val_refs.append(val_ref)

    if attr_ids:
        await conn.execute(
            """
            INSERT INTO entity_attribute_index (
                tenant_id, entity_type, entity_id, attribute_id,
                val_text, val_num, val_ts, val_bool, val_ref_id
            )
            SELECT %s, %s, %s, v.attr_id, v.val_text, v.val_num, v.val_ts, v.val_bool, v.val_ref
            FROM unnest(
                %s::uuid[], %s::text[], %s::numeric(20,6)[],
                %s::timestamptz[], %s::boolean[], %s::uuid[]
            ) AS v(attr_id, val_text, val_num, val_ts, val_bool, val_ref)
            """,
            (
                tenant_id,
                entity_type,
                entity_id,
                attr_ids,
                val_texts,
                val_nums,
                val_tss,
                val_bools,
                val_refs,
            ),
        )
