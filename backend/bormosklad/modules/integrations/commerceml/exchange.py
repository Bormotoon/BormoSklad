"""1C CommerceML 2.0 XML import/export for catalog and orders."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from decimal import Decimal
from typing import Any

import defusedxml.ElementTree as DefusedET
from defusedxml.common import DefusedXmlException
from pydantic import BaseModel

from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney, decimal_to_minor, minor_to_decimal

MAX_COMMERCEML_XML_BYTES = 10 * 1024 * 1024  # 10 MiB


class CommerceMLProduct(BaseModel):
    external_id: str
    name: str
    article: str | None = None
    price_minor: MinorMoney = MinorMoney(0)


class CommerceMLOrder(BaseModel):
    external_id: str
    doc_number: str
    sum_minor: MinorMoney


def _safe_parse_xml(xml_text: str) -> ET.Element:
    if len(xml_text.encode("utf-8", errors="replace")) > MAX_COMMERCEML_XML_BYTES:
        raise BormoSkladError("CommerceML XML payload exceeds maximum allowed size", code=4010)
    try:
        return DefusedET.fromstring(xml_text)
    except DefusedXmlException as exc:
        raise BormoSkladError(f"Unsafe XML payload rejected: {exc}", code=4010) from exc


def export_commerceml_catalog(items: list[dict[str, Any]]) -> tuple[str, str]:
    """Generate CommerceML 2.0 `import.xml` and `offers.xml`."""
    imp_root = ET.Element("КоммерческаяИнформация", ВерсияСхемы="2.08")
    catalog = ET.SubElement(imp_root, "Каталог")
    goods = ET.SubElement(catalog, "Товары")

    off_root = ET.Element("КоммерческаяИнформация", ВерсияСхемы="2.08")
    pkg = ET.SubElement(off_root, "ПакетПредложений")
    offers = ET.SubElement(pkg, "Предложения")

    for it in items:
        eid = str(it["id"])
        t = ET.SubElement(goods, "Товар")
        ET.SubElement(t, "Ид").text = eid
        ET.SubElement(t, "Наименование").text = str(it["name"])
        if it.get("article"):
            ET.SubElement(t, "Артикул").text = str(it["article"])

        off = ET.SubElement(offers, "Предложение")
        ET.SubElement(off, "Ид").text = eid
        ET.SubElement(off, "Наименование").text = str(it["name"])
        prices = ET.SubElement(off, "Цены")
        pr = ET.SubElement(prices, "Цена")
        ET.SubElement(pr, "ЦенаЗаЕдиницу").text = str(
            minor_to_decimal(MinorMoney(int(it.get("buy_price_minor", 0))))
        )

    return (
        ET.tostring(imp_root, encoding="unicode"),
        ET.tostring(off_root, encoding="unicode"),
    )


def parse_commerceml_catalog(
    import_xml: str, offers_xml: str | None = None
) -> list[CommerceMLProduct]:
    """Parse CommerceML 2.0 `import.xml` (+ optional `offers.xml`)."""
    imp_root = _safe_parse_xml(import_xml)
    prices_by_id: dict[str, MinorMoney] = {}

    if offers_xml:
        off_root = _safe_parse_xml(offers_xml)
        for off in off_root.findall(".//Предложение"):
            eid = off.findtext("Ид")
            price_str = off.findtext(".//ЦенаЗаЕдиницу")
            if eid and price_str:
                prices_by_id[eid] = decimal_to_minor(Decimal(price_str))

    products: list[CommerceMLProduct] = []
    for t in imp_root.findall(".//Товар"):
        eid = t.findtext("Ид") or ""
        name = t.findtext("Наименование") or "Unnamed"
        article = t.findtext("Артикул")
        products.append(
            CommerceMLProduct(
                external_id=eid,
                name=name,
                article=article,
                price_minor=prices_by_id.get(eid, MinorMoney(0)),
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


def parse_commerceml_orders(orders_xml: str) -> list[CommerceMLOrder]:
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
                sum_minor=decimal_to_minor(Decimal(s)),
            )
        )
    return out
