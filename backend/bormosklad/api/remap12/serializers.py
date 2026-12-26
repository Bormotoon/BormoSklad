"""Remap 1.2 serializers, timezone/kopek converters, cost masking, and PUT DTOs."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import UUID
from zoneinfo import ZoneInfo

import orjson
from fastapi import Response, status
from pydantic import BaseModel, Field

from bormosklad.api.remap12.meta import build_meta, extract_uuid_from_href
from bormosklad.core.money import MinorMoney


def format_remap_dt(dt: datetime, tz_name: str = "Europe/Moscow") -> str:
    """Format a UTC datetime as Remap 1.2 `"YYYY-MM-DD HH:MM:SS.mmm"` in tenant timezone."""
    local = dt.astimezone(ZoneInfo(tz_name))
    ms = local.microsecond // 1000
    return f"{local.strftime('%Y-%m-%d %H:%M:%S')}.{ms:03d}"


def parse_remap_dt(raw: str, tz_name: str = "Europe/Moscow") -> datetime:
    """Parse Remap 1.2 `"YYYY-MM-DD HH:MM:SS"` (or ISO-8601) into UTC datetime."""
    cleaned = raw.strip().replace(" ", "T")
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz_name))
    return dt.astimezone(UTC)


def minor_to_kopeks(amount: int) -> int:
    """Convert MinorMoney (1/10,000) to Remap 1.2 kopeks (1/100)."""
    return amount // 100


def kopeks_to_minor(kopeks: int) -> MinorMoney:
    """Convert Remap 1.2 kopeks (1/100) to MinorMoney (1/10,000)."""
    return MinorMoney(kopeks * 100)


def mask_cost_fields(payload: Any, *, can_view_cost: bool) -> Any:
    """Recursively strip `buyPrice`, `cost`, and `margin` when `can_view_cost=False`."""
    if can_view_cost:
        return payload
    if isinstance(payload, list):
        items = cast("list[Any]", payload)
        return [mask_cost_fields(item, can_view_cost=False) for item in items]
    if isinstance(payload, dict):
        mapping = cast("dict[str, Any]", payload)
        return {
            k: mask_cost_fields(v, can_view_cost=False)
            for k, v in mapping.items()
            if k not in ("buyPrice", "cost", "margin", "sellCost", "profit")
        }
    return payload


class RemapRef(BaseModel):
    meta: dict[str, Any]


class RemapMoneyValue(BaseModel):
    value: int


class RemapProductPayload(BaseModel):
    name: str | None = None
    code: str | None = None
    article: str | None = None
    externalCode: str | None = None
    syncId: UUID | None = None
    archived: bool | None = None
    buyPrice: RemapMoneyValue | None = None
    salePrices: list[dict[str, Any]] | None = None
    barcodes: list[dict[str, str]] | None = None


class RemapCounterpartyPayload(BaseModel):
    name: str | None = None
    companyType: str | None = None
    inn: str | None = None
    kpp: str | None = None
    ogrn: str | None = None
    email: str | None = None
    phone: str | None = None
    legalAddress: str | None = None
    actualAddress: str | None = None
    code: str | None = None
    externalCode: str | None = None
    syncId: UUID | None = None
    archived: bool | None = None


class RemapStorePayload(BaseModel):
    name: str | None = None
    code: str | None = None
    archived: bool | None = None


class RemapOrganizationPayload(BaseModel):
    name: str | None = None
    inn: str | None = None
    kpp: str | None = None
    code: str | None = None
    syncId: UUID | None = None


def _orjson_decimal_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        text = format(obj, "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".") or "0"
        return orjson.Fragment(text)
    if isinstance(obj, UUID):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def remap_json_response(
    content: Any,
    *,
    status_code: int = status.HTTP_200_OK,
    headers: dict[str, str] | None = None,
) -> Response:
    """Serialize Remap 1.2 JSON preserving Decimal as exact JSON numbers (zero float)."""
    body = orjson.dumps(content, default=_orjson_decimal_default)
    return Response(
        content=body,
        status_code=status_code,
        media_type="application/json",
        headers=headers,
    )


class RemapPositionPayload(BaseModel):
    quantity: Decimal = Field(gt=Decimal("0"))
    price: int = 0
    discount: Decimal = Decimal("0")
    vat: int = 0
    reserve: Decimal = Decimal("0")
    assortment: RemapRef


class RemapDocumentPayload(BaseModel):
    name: str | None = None
    moment: str | None = None
    applicable: bool | None = None
    organization: RemapRef | None = None
    agent: RemapRef | None = None
    store: RemapRef | None = None
    targetStore: RemapRef | None = None
    syncId: UUID | None = None
    externalCode: str | None = None
    positions: list[RemapPositionPayload] | None = None


def serialize_assortment_remap(
    row: dict[str, Any],
    *,
    base_url: str,
    tz_name: str,
    can_view_cost: bool,
    stock_row: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entity_type = str(row.get("kind", "product"))
    eid = row["id"]
    out: dict[str, Any] = {
        "meta": build_meta(base_url, entity_type, eid),
        "id": str(eid),
        "name": row["name"],
        "code": row.get("code"),
        "article": row.get("article"),
        "externalCode": row.get("external_code"),
        "syncId": str(row["sync_id"]) if row.get("sync_id") else None,
        "archived": bool(row.get("archived", False)),
        "updated": format_remap_dt(row["updated_at"], tz_name),
        "salePrices": row.get("sale_prices", []),
        "barcodes": row.get("barcodes", []),
    }
    if can_view_cost:
        out["buyPrice"] = {"value": minor_to_kopeks(int(row.get("buy_price_minor", 0)))}
    if stock_row is not None:
        out["stock"] = Decimal(str(stock_row.get("stock_qty", 0)))
        out["reserve"] = Decimal(str(stock_row.get("reserve_qty", 0)))
        out["inTransit"] = Decimal(str(stock_row.get("intransit_qty", 0)))
        out["quantity"] = Decimal(str(stock_row.get("available_qty", 0)))
    return out


def serialize_counterparty_remap(
    row: dict[str, Any],
    *,
    base_url: str,
    tz_name: str,
) -> dict[str, Any]:
    eid = row["id"]
    return {
        "meta": build_meta(base_url, "counterparty", eid),
        "id": str(eid),
        "name": row["name"],
        "companyType": row.get("company_type", "legal"),
        "inn": row.get("inn"),
        "kpp": row.get("kpp"),
        "ogrn": row.get("ogrn"),
        "email": row.get("email"),
        "phone": row.get("phone"),
        "legalAddress": row.get("legal_address"),
        "actualAddress": row.get("actual_address"),
        "code": row.get("code"),
        "externalCode": row.get("external_code"),
        "syncId": str(row["sync_id"]) if row.get("sync_id") else None,
        "archived": bool(row.get("archived", False)),
        "updated": format_remap_dt(row["updated_at"], tz_name),
    }


def serialize_organization_remap(
    row: dict[str, Any],
    *,
    base_url: str,
    tz_name: str,
) -> dict[str, Any]:
    eid = row["id"]
    return {
        "meta": build_meta(base_url, "organization", eid),
        "id": str(eid),
        "name": row["name"],
        "inn": row.get("inn"),
        "kpp": row.get("kpp"),
        "code": row.get("code"),
        "syncId": str(row["sync_id"]) if row.get("sync_id") else None,
        "archived": bool(row.get("archived", False)),
        "updated": format_remap_dt(row["updated_at"], tz_name),
    }


def serialize_store_remap(row: dict[str, Any], *, base_url: str) -> dict[str, Any]:
    eid = row["id"]
    return {
        "meta": build_meta(base_url, "store", eid),
        "id": str(eid),
        "name": row["name"],
        "code": row.get("code"),
        "archived": bool(row.get("archived", False)),
    }


def serialize_document_remap(
    doc: dict[str, Any],
    lines: list[dict[str, Any]],
    *,
    base_url: str,
    tz_name: str,
    can_view_cost: bool,
) -> dict[str, Any]:
    doc_type = str(doc["doc_type"])
    eid = doc["id"]
    out: dict[str, Any] = {
        "meta": build_meta(base_url, doc_type, eid),
        "id": str(eid),
        "name": doc["doc_number"],
        "moment": format_remap_dt(doc["moment"], tz_name),
        "applicable": bool(doc["applicable"]),
        "sum": minor_to_kopeks(int(doc["sum_minor"])),
        "syncId": str(doc["sync_id"]) if doc.get("sync_id") else None,
        "externalCode": doc.get("external_code"),
        "updated": format_remap_dt(doc["updated_at"], tz_name),
        "organization": {
            "meta": build_meta(base_url, "organization", doc["organization_id"]),
        },
    }
    if doc.get("counterparty_id"):
        out["agent"] = {"meta": build_meta(base_url, "counterparty", doc["counterparty_id"])}
    if doc.get("warehouse_id"):
        out["store"] = {"meta": build_meta(base_url, "store", doc["warehouse_id"])}
    if doc.get("target_wh_id"):
        out["targetStore"] = {"meta": build_meta(base_url, "store", doc["target_wh_id"])}

    pos_rows: list[dict[str, Any]] = []
    for ln in lines:
        p: dict[str, Any] = {
            "id": str(ln["id"]),
            "quantity": Decimal(str(ln["quantity"])),
            "price": minor_to_kopeks(int(ln["price_minor"])),
            "discount": Decimal(int(ln.get("discount_bps", 0))) / Decimal("100"),
            "vat": int(ln.get("vat_rate", 0)),
            "reserve": Decimal(str(ln.get("reserve_qty", 0))),
            "assortment": {
                "meta": build_meta(
                    base_url,
                    str(ln.get("assortment_kind") or "product"),
                    ln["assortment_id"],
                )
            },
        }
        if can_view_cost:
            p["cost"] = minor_to_kopeks(int(ln.get("computed_cost_minor", 0)))
        pos_rows.append(p)

    out["positions"] = {
        "meta": {
            "href": f"{base_url.rstrip('/')}/api/remap/1.2/entity/{doc_type}/{eid}/positions",
            "type": f"{doc_type}position",
            "mediaType": "application/json",
            "size": len(pos_rows),
            "limit": 100,
            "offset": 0,
        },
        "rows": pos_rows,
    }
    return out


def ref_to_uuid(ref: RemapRef | None) -> UUID | None:
    if ref is None:
        return None
    href = ref.meta.get("href")
    if isinstance(href, str):
        return extract_uuid_from_href(href)
    return None
