"""1C CommerceML 2.0 XML import/export for catalog and orders."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation
from typing import Any, cast

import defusedxml.ElementTree as DefusedET
from defusedxml.common import DefusedXmlException
from pydantic import BaseModel, Field

from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney, decimal_to_minor, minor_to_decimal

MAX_COMMERCEML_XML_BYTES = 10 * 1024 * 1024  # 10 MiB


class CommerceMLProduct(BaseModel):
    external_id: str
    name: str
    article: str | None = None
    price_minor: MinorMoney = MinorMoney(0)
    barcodes: list[str] = Field(default_factory=list)
    quantity: Decimal = Decimal("0")
    vat_rate: int | None = None


class CommerceMLOrder(BaseModel):
    external_id: str
    doc_number: str
    sum_minor: MinorMoney


def _parse_cml_decimal(raw: str | None, *, default: str = "0") -> Decimal:
    text = (raw if raw is not None else default).strip().replace("\xa0", "").replace(" ", "")
    if not text:
        text = default
    text = text.replace(",", ".")
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise BormoSkladError(
            f"Invalid numeric value in CommerceML XML: {raw!r}",
            code=4010,
        ) from exc


def decode_xml_input(xml_input: str | bytes) -> str:
    if isinstance(xml_input, bytes):
        if len(xml_input) > MAX_COMMERCEML_XML_BYTES:
            raise BormoSkladError("CommerceML XML payload exceeds maximum allowed size", code=4010)
        head = xml_input[:256].decode("ascii", errors="ignore").lower()
        if "windows-1251" in head or "cp1251" in head:
            text = xml_input.decode("windows-1251")
            return re.sub(
                r'(<\?xml\b[^?]*?encoding=["\'])(?:windows-1251|cp1251)(["\'][^?]*\?>)',
                r"\1utf-8\2",
                text,
                count=1,
                flags=re.IGNORECASE,
            )
        return xml_input.decode("utf-8")
    if len(xml_input.encode("utf-8", errors="replace")) > MAX_COMMERCEML_XML_BYTES:
        raise BormoSkladError("CommerceML XML payload exceeds maximum allowed size", code=4010)
    return xml_input


_decode_xml_input = decode_xml_input


def _safe_parse_xml(xml_input: str | bytes) -> ET.Element:
    xml_text = _decode_xml_input(xml_input)
    try:
        return DefusedET.fromstring(xml_text)
    except DefusedXmlException as exc:
        raise BormoSkladError(f"Unsafe XML payload rejected: {exc}", code=4010) from exc


def _extract_sale_price_minor(it: dict[str, Any]) -> MinorMoney:
    if it.get("sale_price_minor") is not None:
        return MinorMoney(int(it["sale_price_minor"]))
    raw_prices = it.get("sale_prices") or it.get("salePrices")
    if isinstance(raw_prices, list) and raw_prices:
        first = cast("list[Any]", raw_prices)[0]
        if isinstance(first, dict):
            first_d = cast("dict[str, Any]", first)
            if first_d.get("value") is not None:
                return MinorMoney(int(first_d["value"]) * 100)
    return MinorMoney(0)


def export_commerceml_catalog(items: list[dict[str, Any]]) -> tuple[str, str]:
    """Generate CommerceML 2.0 `import.xml` and `offers.xml`."""
    imp_root = ET.Element("КоммерческаяИнформация", ВерсияСхемы="2.08")
    catalog = ET.SubElement(imp_root, "Каталог")
    goods = ET.SubElement(catalog, "Товары")

    off_root = ET.Element("КоммерческаяИнформация", ВерсияСхемы="2.08")
    pkg = ET.SubElement(off_root, "ПакетПредложений")
    price_types = ET.SubElement(pkg, "ТипыЦен")
    pt = ET.SubElement(price_types, "ТипЦены")
    ET.SubElement(pt, "Ид").text = "retail"
    ET.SubElement(pt, "Наименование").text = "Розничная"
    ET.SubElement(pt, "Валюта").text = "RUB"
    offers = ET.SubElement(pkg, "Предложения")

    for it in items:
        eid = str(it["id"])
        t = ET.SubElement(goods, "Товар")
        ET.SubElement(t, "Ид").text = eid
        ET.SubElement(t, "Наименование").text = str(it["name"])
        if it.get("article"):
            ET.SubElement(t, "Артикул").text = str(it["article"])
        raw_barcodes = it.get("barcodes")
        if isinstance(raw_barcodes, list):
            for bc in cast("list[Any]", raw_barcodes):
                if isinstance(bc, dict):
                    bc_d = cast("dict[str, Any]", bc)
                    bc_val = str(
                        bc_d.get("ean13")
                        or bc_d.get("code128")
                        or bc_d.get("gtin")
                        or bc_d.get("value")
                        or ""
                    )
                else:
                    bc_val = str(bc)
                if bc_val:
                    ET.SubElement(t, "Штрихкод").text = bc_val
                    break

        off = ET.SubElement(offers, "Предложение")
        ET.SubElement(off, "Ид").text = eid
        ET.SubElement(off, "Наименование").text = str(it["name"])
        ET.SubElement(off, "Количество").text = str(it.get("stock_qty", it.get("quantity", 0)))
        prices = ET.SubElement(off, "Цены")
        pr = ET.SubElement(prices, "Цена")
        ET.SubElement(pr, "ИдТипаЦены").text = "retail"
        ET.SubElement(pr, "ЦенаЗаЕдиницу").text = str(
            minor_to_decimal(_extract_sale_price_minor(it))
        )
        ET.SubElement(pr, "Валюта").text = str(it.get("currency", "RUB"))

    return (
        ET.tostring(imp_root, encoding="unicode"),
        ET.tostring(off_root, encoding="unicode"),
    )


def parse_commerceml_catalog(
    import_xml: str | bytes, offers_xml: str | bytes | None = None
) -> list[CommerceMLProduct]:
    """Parse CommerceML 2.0 `import.xml` (+ optional `offers.xml`)."""
    imp_root = _safe_parse_xml(import_xml)
    prices_by_id: dict[str, MinorMoney] = {}
    qty_by_id: dict[str, Decimal] = {}

    if offers_xml:
        off_root = _safe_parse_xml(offers_xml)
        for off in off_root.findall(".//Предложение"):
            eid = off.findtext("Ид")
            if not eid:
                continue
            price_str = off.findtext(".//ЦенаЗаЕдиницу")
            if price_str:
                prices_by_id[eid] = decimal_to_minor(_parse_cml_decimal(price_str))
            qty_str = off.findtext("Количество")
            if qty_str:
                qty_by_id[eid] = _parse_cml_decimal(qty_str)

    products: list[CommerceMLProduct] = []
    for t in imp_root.findall(".//Товар"):
        eid = t.findtext("Ид") or ""
        name = t.findtext("Наименование") or "Unnamed"
        article = t.findtext("Артикул")
        barcodes = [
            bc.text.strip() for bc in t.findall(".//Штрихкод") if bc.text and bc.text.strip()
        ]
        vat_rate: int | None = None
        for tax in t.findall(".//СтавкиНалогов/СтавкаНалога"):
            tax_name = (tax.findtext("Наименование") or "").upper()
            rate_raw = tax.findtext("Ставка")
            if rate_raw and ("НДС" in tax_name or not tax_name):
                rate_clean = rate_raw.strip().rstrip("%")
                if rate_clean.isdigit():
                    vat_rate = int(rate_clean)
                    break
        products.append(
            CommerceMLProduct(
                external_id=eid,
                name=name,
                article=article,
                price_minor=prices_by_id.get(eid, MinorMoney(0)),
                barcodes=barcodes,
                quantity=qty_by_id.get(eid, Decimal("0")),
                vat_rate=vat_rate,
            )
        )
    return products


def export_commerceml_orders(orders: list[CommerceMLOrder]) -> str:
    root = ET.Element("КоммерческаяИнформация", ВерсияСхемы="2.08")
    for o in orders:
        doc = ET.SubElement(root, "Документ")
        ET.SubElement(doc, "Ид").text = o.external_id
        ET.SubElement(doc, "Номер").text = o.doc_number
        ET.SubElement(doc, "Сумма").text = str(minor_to_decimal(o.sum_minor))
    return ET.tostring(root, encoding="unicode")


def parse_commerceml_orders(orders_xml: str | bytes) -> list[CommerceMLOrder]:
    root = _safe_parse_xml(orders_xml)
    out: list[CommerceMLOrder] = []
    for doc in root.findall(".//Документ"):
        eid = doc.findtext("Ид") or ""
        num = doc.findtext("Номер") or ""
        s = doc.findtext("Сумма") or "0"
        out.append(
            CommerceMLOrder(
                external_id=eid,
                doc_number=num,
                sum_minor=decimal_to_minor(_parse_cml_decimal(s)),
            )
        )
    return out
