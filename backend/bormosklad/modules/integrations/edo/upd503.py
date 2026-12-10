"""Formalized EDO UPD 5.03 XML (ON_NSCHFDOPPR, Order FNS 970@/1032@) export & import."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import defusedxml.ElementTree as DefusedET
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7

if TYPE_CHECKING:
    from psycopg import AsyncConnection

_SUPPORTED_VAT_LABELS: dict[int, str] = {
    0: "0%",
    5: "5%",
    7: "7%",
    10: "10%",
    20: "20%",
    22: "22%",
}


@dataclass(frozen=True)
class ParsedUpd503Item:
    line_no: int
    name: str
    okei: str
    quantity: Decimal
    price_minor: MinorMoney
    vat_rate: int
    vat_label: str
    sum_without_vat_minor: MinorMoney
    sum_with_vat_minor: MinorMoney
    tracking_codes: list[str]
    gtin: str | None
    osu_qty: Decimal | None


@dataclass(frozen=True)
class ParsedUpd503:
    file_id: str
    format_version: str
    doc_number: str
    doc_date: date
    seller_name: str
    seller_inn: str | None
    seller_kpp: str | None
    buyer_name: str
    buyer_inn: str | None
    buyer_kpp: str | None
    items: list[ParsedUpd503Item]


class Upd503ImportResult(BaseModel):
    document_id: UUID
    doc_number: str
    lines_count: int


def _strip_cost_fields(data: Any) -> Any:
    if isinstance(data, list):
        return [_strip_cost_fields(x) for x in cast("list[Any]", data)]
    if isinstance(data, dict):
        return {
            str(k): _strip_cost_fields(v)
            for k, v in cast("dict[Any, Any]", data).items()
            if k not in ("computed_cost_minor", "buy_price_minor", "buyPrice", "cost", "margin")
        }
    return data


def _minor_to_rub_str(amount_minor: int) -> str:
    val = (Decimal(amount_minor) / Decimal("10000")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    return f"{val:.2f}"


def _rub_str_to_minor(raw: str | None) -> MinorMoney:
    if not raw or not raw.strip():
        return MinorMoney(0)
    val = Decimal(raw.strip().replace(" ", "").replace(",", "."))
    return MinorMoney(int((val * Decimal("10000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def _parse_vat_label(label: str) -> int:
    s = label.strip().lower()
    if s in ("без ндс", "0%", "0"):
        return 0
    if s in ("5%", "5/105"):
        return 5
    if s in ("7%", "7/107"):
        return 7
    if s in ("10%", "10/110"):
        return 10
    if s in ("20%", "20/120"):
        return 20
    if s in ("22%", "22/122"):
        return 22
    digits = "".join(ch for ch in s if ch.isdigit())
    return int(digits) if digits else 0


def _compute_line_vat(
    line_total_minor: int,
    *,
    vat_enabled: bool,
    vat_included: bool,
    vat_rate: int,
) -> tuple[int, int, int, str]:
    """Return `(without_vat_minor, vat_minor, with_vat_minor, vat_label)` using Decimal."""
    if not vat_enabled:
        return line_total_minor, 0, line_total_minor, "без НДС"
    if vat_rate == 0:
        return line_total_minor, 0, line_total_minor, "0%"

    rate_dec = Decimal(vat_rate)
    total_dec = Decimal(line_total_minor)
    if vat_included:
        vat_dec = (total_dec * rate_dec / (Decimal("100") + rate_dec)).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
        vat_minor = int(vat_dec)
        without_vat = line_total_minor - vat_minor
        with_vat = line_total_minor
        label = (
            f"{vat_rate}/{100 + vat_rate}"
            if vat_rate in (5, 7)
            else _SUPPORTED_VAT_LABELS.get(vat_rate, f"{vat_rate}%")
        )
        return without_vat, vat_minor, with_vat, label

    vat_dec = (total_dec * rate_dec / Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    vat_minor = int(vat_dec)
    without_vat = line_total_minor
    with_vat = line_total_minor + vat_minor
    label = _SUPPORTED_VAT_LABELS.get(vat_rate, f"{vat_rate}%")
    return without_vat, vat_minor, with_vat, label


def export_upd_503_xml(
    document_data: dict[str, Any],
    *,
    can_view_cost: bool = True,
) -> tuple[str, bytes]:
    """Generate formalized FNS UPD 5.03 XML (`ON_NSCHFDOPPR_...`) with 2025-2026 VAT and KIZ/OSU."""
    data: dict[str, Any] = (
        dict(document_data) if can_view_cost else dict(_strip_cost_fields(document_data))
    )
    now = datetime.now(UTC)
    doc_id = str(data.get("id") or uuid7())
    doc_number = str(data.get("doc_number") or "1")
    raw_moment = data.get("moment")
    if isinstance(raw_moment, datetime):
        doc_dt = raw_moment
    elif isinstance(raw_moment, str) and raw_moment:
        doc_dt = datetime.fromisoformat(raw_moment)
    else:
        doc_dt = now

    seller_inn = str(data.get("organization_inn") or "0000000000")
    seller_kpp = str(data.get("organization_kpp") or "000000000")
    seller_name = str(data.get("organization_name") or "Организация")
    seller_addr = str(data.get("organization_address") or "Россия")

    buyer_inn = str(data.get("counterparty_inn") or "0000000000")
    buyer_kpp = str(data.get("counterparty_kpp") or "000000000")
    buyer_name = str(data.get("counterparty_name") or "Покупатель")
    buyer_addr = str(data.get("counterparty_address") or "Россия")

    file_id = f"ON_NSCHFDOPPR_{buyer_inn}_{seller_inn}_{doc_dt.strftime('%Y%m%d')}_{doc_id}"

    root = ET.Element(
        "Файл",
        {
            "ИдФайл": file_id,
            "ВерсФорм": "5.03",
            "ВерсПрог": "BormoSklad",
        },
    )
    doc_el = ET.SubElement(
        root,
        "Документ",
        {
            "КНД": "1115131",
            "Функция": "СЧФДОП",
            "ДатаИнфПр": now.strftime("%d.%m.%Y"),
            "ВремИнфПр": now.strftime("%H.%M.%S"),
        },
    )
    sv_schf = ET.SubElement(
        doc_el,
        "СвСчФакт",
        {
            "НомерСчФ": doc_number,
            "ДатаСчФ": doc_dt.strftime("%d.%m.%Y"),
            "КодОКВ": "643",
        },
    )

    sv_prod = ET.SubElement(sv_schf, "СвПрод")
    id_sv_prod = ET.SubElement(sv_prod, "ИдСв")
    ET.SubElement(
        id_sv_prod,
        "СвЮЛ",
        {"НаимОрг": seller_name, "ИННЮЛ": seller_inn, "КПП": seller_kpp},
    )
    addr_prod = ET.SubElement(sv_prod, "Адрес")
    ET.SubElement(addr_prod, "АдрИнф", {"КодСтр": "643", "АдрТекст": seller_addr})

    sv_pokup = ET.SubElement(sv_schf, "СвПокуп")
    id_sv_pokup = ET.SubElement(sv_pokup, "ИдСв")
    ET.SubElement(
        id_sv_pokup,
        "СвЮЛ",
        {"НаимОрг": buyer_name, "ИННЮЛ": buyer_inn, "КПП": buyer_kpp},
    )
    addr_pokup = ET.SubElement(sv_pokup, "Адрес")
    ET.SubElement(addr_pokup, "АдрИнф", {"КодСтр": "643", "АдрТекст": buyer_addr})

    tabl = ET.SubElement(doc_el, "ТаблСчФакт")

    vat_enabled = bool(data.get("vat_enabled", False))
    vat_included = bool(data.get("vat_included", True))
    doc_attrs = data.get("attributes_json")
    doc_osu_mode = (
        bool(cast("dict[str, Any]", doc_attrs).get("osu_mode", False))
        if isinstance(doc_attrs, dict)
        else False
    )

    total_without_vat = 0
    total_vat = 0
    total_with_vat = 0

    positions: list[dict[str, Any]] = list(data.get("positions") or [])
    for idx, pos in enumerate(positions, start=1):
        qty_dec = Decimal(str(pos.get("quantity") or "1"))
        price_minor = int(pos.get("price_minor") or 0)
        discount_bps = int(pos.get("discount_bps") or 0)
        raw_line_minor = int(
            (
                Decimal(price_minor) * qty_dec * Decimal(10_000 - discount_bps) / Decimal("10000")
            ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        )
        vat_rate = int(pos.get("vat_rate") or 0)
        without_vat, vat_minor, with_vat, vat_label = _compute_line_vat(
            raw_line_minor,
            vat_enabled=vat_enabled,
            vat_included=vat_included,
            vat_rate=vat_rate,
        )
        total_without_vat += without_vat
        total_vat += vat_minor
        total_with_vat += with_vat

        qty_str = f"{qty_dec.normalize():f}"
        sved_tov = ET.SubElement(
            tabl,
            "СведТов",
            {
                "НомСтр": str(idx),
                "НаимТов": str(pos.get("assortment_name") or pos.get("name") or f"Товар {idx}"),
                "ОКЕИ_Тов": str(pos.get("okei") or "796"),
                "КолТов": qty_str,
                "ЦенаТов": _minor_to_rub_str(price_minor),
                "СтТовБезНДС": _minor_to_rub_str(without_vat),
                "НалСт": vat_label,
                "СтТовУчНал": _minor_to_rub_str(with_vat),
            },
        )
        sum_nal_el = ET.SubElement(sved_tov, "СумНал")
        if vat_label == "без НДС":
            bez_nds = ET.SubElement(sum_nal_el, "БезНДС")
            bez_nds.text = "без НДС"
        else:
            nal_val = ET.SubElement(sum_nal_el, "СумНал")
            nal_val.text = _minor_to_rub_str(vat_minor)

        raw_codes = cast("list[Any]", pos.get("tracking_codes") or [])
        tracking_codes = [str(c) for c in raw_codes if str(c).strip()]
        gtin_raw = str(pos.get("gtin") or "").strip()
        line_osu = bool(pos.get("osu_mode", doc_osu_mode))

        if tracking_codes or gtin_raw:
            dop = ET.SubElement(sved_tov, "ДопСведТов")
            ident = ET.SubElement(dop, "НомСредИдентТов")
            if tracking_codes and not line_osu:
                for code in tracking_codes:
                    kiz_el = ET.SubElement(ident, "КИЗ")
                    kiz_el.text = code
            elif gtin_raw:
                gtin_el = ET.SubElement(ident, "ГТИН")
                gtin_el.text = gtin_raw.zfill(14)
                kol_el = ET.SubElement(ident, "КолВедМарк")
                kol_el.text = qty_str

    vsego = ET.SubElement(
        tabl,
        "ВсегоОпл",
        {
            "СтТовБезНДСВсего": _minor_to_rub_str(total_without_vat),
            "СтТовУчНалВсего": _minor_to_rub_str(total_with_vat),
        },
    )
    sum_nal_vsego = ET.SubElement(vsego, "СумНалВсего")
    sum_nal_vsego_val = ET.SubElement(sum_nal_vsego, "СумНал")
    sum_nal_vsego_val.text = _minor_to_rub_str(total_vat)

    xml_bytes = b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="utf-8")
    return f"{file_id}.xml", xml_bytes


def parse_upd_503_xml(xml_bytes: bytes) -> ParsedUpd503:
    """Safely parse formalized UPD 5.03 XML via `defusedxml`."""
    root = DefusedET.fromstring(xml_bytes)
    file_id = str(root.attrib.get("ИдФайл") or "")
    format_version = str(root.attrib.get("ВерсФорм") or "5.03")

    doc_el = root.find("Документ")
    if doc_el is None:
        raise ValueError("Missing <Документ> element in UPD 5.03 XML")
    sv_schf = doc_el.find("СвСчФакт")
    if sv_schf is None:
        raise ValueError("Missing <СвСчФакт> element in UPD 5.03 XML")

    doc_number = str(sv_schf.attrib.get("НомерСчФ") or "1")
    raw_date = str(sv_schf.attrib.get("ДатаСчФ") or "").strip()
    doc_date = (
        datetime.strptime(raw_date, "%d.%m.%Y").replace(tzinfo=UTC).date()
        if raw_date
        else datetime.now(UTC).date()
    )

    def _read_party(tag: str) -> tuple[str, str | None, str | None]:
        party = sv_schf.find(tag)
        if party is None:
            return ("Контрагент", None, None)
        sv_ul = party.find(".//СвЮЛ")
        if sv_ul is not None:
            return (
                str(sv_ul.attrib.get("НаимОрг") or "Контрагент"),
                sv_ul.attrib.get("ИННЮЛ"),
                sv_ul.attrib.get("КПП"),
            )
        sv_ip = party.find(".//СвИП")
        if sv_ip is not None:
            return (
                str(sv_ip.attrib.get("ИННФЛ") or "ИП"),
                sv_ip.attrib.get("ИННФЛ"),
                None,
            )
        return ("Контрагент", None, None)

    seller_name, seller_inn, seller_kpp = _read_party("СвПрод")
    buyer_name, buyer_inn, buyer_kpp = _read_party("СвПокуп")

    items: list[ParsedUpd503Item] = []
    tabl = doc_el.find("ТаблСчФакт")
    if tabl is not None:
        for idx, sved in enumerate(tabl.findall("СведТов"), start=1):
            qty_raw = str(sved.attrib.get("КолТов") or "1").replace(",", ".")
            qty_dec = Decimal(qty_raw)
            price_minor = _rub_str_to_minor(sved.attrib.get("ЦенаТов"))
            vat_label = str(sved.attrib.get("НалСт") or "без НДС")
            vat_rate = _parse_vat_label(vat_label)
            sum_wo = _rub_str_to_minor(sved.attrib.get("СтТовБезНДС"))
            sum_w = _rub_str_to_minor(sved.attrib.get("СтТовУчНал"))

            tracking_codes = [
                (el.text or "").strip() for el in sved.findall(".//КИЗ") if (el.text or "").strip()
            ]
            gtin_el = sved.find(".//ГТИН")
            gtin = (gtin_el.text or "").strip() if gtin_el is not None else None
            osu_el = sved.find(".//КолВедМарк")
            osu_qty = (
                Decimal((osu_el.text or "0").strip().replace(",", "."))
                if osu_el is not None and (osu_el.text or "").strip()
                else None
            )

            items.append(
                ParsedUpd503Item(
                    line_no=int(sved.attrib.get("НомСтр") or idx),
                    name=str(sved.attrib.get("НаимТов") or f"Товар {idx}"),
                    okei=str(sved.attrib.get("ОКЕИ_Тов") or "796"),
                    quantity=qty_dec,
                    price_minor=price_minor,
                    vat_rate=vat_rate,
                    vat_label=vat_label,
                    sum_without_vat_minor=sum_wo,
                    sum_with_vat_minor=sum_w,
                    tracking_codes=tracking_codes,
                    gtin=gtin,
                    osu_qty=osu_qty,
                )
            )

    return ParsedUpd503(
        file_id=file_id,
        format_version=format_version,
        doc_number=doc_number,
        doc_date=doc_date,
        seller_name=seller_name,
        seller_inn=seller_inn,
        seller_kpp=seller_kpp,
        buyer_name=buyer_name,
        buyer_inn=buyer_inn,
        buyer_kpp=buyer_kpp,
        items=items,
    )


async def import_upd_503_to_supply_in_tx(
    conn: AsyncConnection,
    tenant_id: UUID,
    xml_bytes: bytes,
    *,
    organization_id: UUID | None = None,
    warehouse_id: UUID | None = None,
) -> Upd503ImportResult:
    """Import an incoming UPD 5.03 XML into a `supply` document inside `tenant_tx`."""
    parsed = parse_upd_503_xml(xml_bytes)

    async with conn.cursor(row_factory=dict_row) as cur:
        if organization_id is not None:
            org_id = organization_id
        else:
            await cur.execute(
                "SELECT id FROM organizations WHERE tenant_id = %s AND archived = FALSE LIMIT 1",
                (tenant_id,),
            )
            org_row = await cur.fetchone()
            if org_row is None:
                raise ValueError("No organization found for tenant")
            org_id = UUID(str(org_row["id"]))

        if warehouse_id is not None:
            wh_id = warehouse_id
        else:
            await cur.execute(
                "SELECT id FROM warehouses WHERE tenant_id = %s AND archived = FALSE LIMIT 1",
                (tenant_id,),
            )
            wh_row = await cur.fetchone()
            if wh_row is None:
                raise ValueError("No warehouse found for tenant")
            wh_id = UUID(str(wh_row["id"]))

        cp_id: UUID | None = None
        if parsed.seller_inn:
            await cur.execute(
                "SELECT id FROM counterparties "
                "WHERE tenant_id = %s AND inn = %s AND archived = FALSE LIMIT 1",
                (tenant_id, parsed.seller_inn),
            )
            cp_row = await cur.fetchone()
            if cp_row is not None:
                cp_id = UUID(str(cp_row["id"]))
        if cp_id is None:
            cp_id = uuid7()
            await cur.execute(
                """
                INSERT INTO counterparties (
                    id, tenant_id, name, company_type, inn, kpp,
                    attributes_json, shared, archived, updated_at
                ) VALUES (%s, %s, %s, 'legal', %s, %s, '{}'::jsonb, TRUE, FALSE, NOW())
                """,
                (cp_id, tenant_id, parsed.seller_name, parsed.seller_inn, parsed.seller_kpp),
            )

    line_rows: list[tuple[int, UUID, ParsedUpd503Item]] = []
    sum_minor = 0
    for idx, item in enumerate(parsed.items, start=1):
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT id FROM assortment WHERE tenant_id = %s AND name = %s LIMIT 1",
                (tenant_id, item.name),
            )
            sku_row = await cur.fetchone()
        if sku_row is not None:
            assortment_id = UUID(str(sku_row["id"]))
        else:
            assortment_id = uuid7()
            tracking_type = "MARKING" if (item.tracking_codes or item.gtin) else "NONE"
            barcodes = [{"type": "EAN13", "value": item.gtin}] if item.gtin else []
            await conn.execute(
                """
                INSERT INTO assortment (
                    id, tenant_id, kind, name, uom_code, weight_grams, volume_ml,
                    buy_price_minor, sale_prices, barcodes, tracking_type,
                    bundle_overhead_minor, attributes_json, shared, archived, updated_at
                )
                VALUES (
                    %s, %s, 'product', %s, 'pcs', 0, 0,
                    %s, '[]'::jsonb, %s, %s,
                    0, '{}'::jsonb, TRUE, FALSE, NOW()
                )
                """,
                (
                    assortment_id,
                    tenant_id,
                    item.name,
                    int(item.price_minor),
                    Jsonb(barcodes),
                    tracking_type,
                ),
            )
        sum_minor += int(item.sum_with_vat_minor) or int(
            (Decimal(int(item.price_minor)) * item.quantity).quantize(Decimal("1"))
        )
        line_rows.append((idx, assortment_id, item))

    doc_id = uuid7()
    moment_dt = datetime(
        parsed.doc_date.year,
        parsed.doc_date.month,
        parsed.doc_date.day,
        tzinfo=UTC,
    )
    vat_enabled = any(it.vat_rate > 0 for it in parsed.items)
    await conn.execute(
        """
        INSERT INTO documents (
            id, tenant_id, doc_type, doc_number, moment, applicable,
            organization_id, counterparty_id, warehouse_id,
            currency_code, currency_rate, sum_minor,
            vat_enabled, vat_included, overhead_minor, overhead_dist,
            reserve_mode, attributes_json, shared, revision, updated_at
        )
        VALUES (
            %s, %s, 'supply', %s, %s, FALSE,
            %s, %s, %s,
            'RUB', 1.0, %s,
            %s, TRUE, 0, 'price',
            'NONE', %s, TRUE, 1, NOW()
        )
        """,
        (
            doc_id,
            tenant_id,
            parsed.doc_number,
            moment_dt,
            org_id,
            cp_id,
            wh_id,
            sum_minor,
            vat_enabled,
            Jsonb({"edo_file_id": parsed.file_id, "edo_format": parsed.format_version}),
        ),
    )
    for line_no, assortment_id, item in line_rows:
        await conn.execute(
            """
            INSERT INTO document_lines (
                id, tenant_id, document_id, line_no, assortment_id,
                quantity, reserve_qty, intransit_qty, price_minor,
                discount_bps, vat_rate, allocated_overhead_minor,
                computed_cost_minor, has_negative_cost, tracking_codes
            )
            VALUES (
                %s, %s, %s, %s, %s,
                %s, 0, 0, %s,
                0, %s, 0,
                0, FALSE, %s
            )
            """,
            (
                uuid7(),
                tenant_id,
                doc_id,
                line_no,
                assortment_id,
                item.quantity,
                int(item.price_minor),
                item.vat_rate,
                item.tracking_codes,
            ),
        )
    return Upd503ImportResult(
        document_id=doc_id,
        doc_number=parsed.doc_number,
        lines_count=len(line_rows),
    )
