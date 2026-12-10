"""Unit tests for 1CClientBankExchange (v1.02/v1.03) and EDO UPD 5.03 XML."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from bormosklad.core.money import MinorMoney
from bormosklad.modules.finance.bank_exchange import (
    export_bank_payment_orders,
    parse_1c_bank_exchange,
)
from bormosklad.modules.integrations.edo.upd503 import (
    export_upd_503_xml,
    parse_upd_503_xml,
)


@pytest.mark.unit
def test_parse_1c_bank_exchange_windows1251_and_export_roundtrip() -> None:
    raw_text = (
        "1CClientBankExchange\r\n"
        "ВерсияФормата=1.02\r\n"
        "Кодировка=Windows\r\n"
        "СекцияРасчСчет\r\n"
        "РасчСчет=40702810100000000001\r\n"
        "КонецРасчСчет\r\n"
        "СекцияДокумент=Платежное поручение\r\n"
        "Номер=145\r\n"
        "Дата=10.12.2026\r\n"
        "Сумма=15234.56\r\n"
        "Плательщик1=ООО Покупатель\r\n"
        "ПлательщикИНН=7701234567\r\n"
        "ПлательщикКПП=770101001\r\n"
        "ПлательщикСчет=40702810200000000002\r\n"
        "Получатель1=ООО Наша Компания\r\n"
        "ПолучательИНН=7707654321\r\n"
        "ПолучательКПП=770701001\r\n"
        "ПолучательСчет=40702810100000000001\r\n"
        "ДатаПоступило=10.12.2026\r\n"
        "НазначениеПлатежа=Оплата по счету № INV-145 без НДС\r\n"
        "КонецДокумента\r\n"
        "КонецФайла\r\n"
    )
    parsed = parse_1c_bank_exchange(raw_text.encode("windows-1251"))
    assert parsed.version == "1.02"
    assert parsed.account_number == "40702810100000000001"
    assert len(parsed.documents) == 1
    doc = parsed.documents[0]
    assert doc.doc_number == "145"
    assert doc.amount_minor == MinorMoney(15234_5600)
    assert doc.payer_inn == "7701234567"
    assert doc.payee_inn == "7707654321"
    assert "INV-145" in doc.purpose

    cp_id = uuid4()
    exported = export_bank_payment_orders(
        payments=[
            {
                "doc_type": "paymentout",
                "doc_number": "77",
                "moment": datetime(2026, 12, 10, tzinfo=UTC),
                "counterparty_id": cp_id,
                "amount_minor": 5000_2500,
                "purpose": "Оплата поставщику",
            }
        ],
        org={"name": "ООО Наша Компания", "inn": "7707654321", "kpp": "770701001"},
        counterparties_by_id={
            cp_id: {"name": "ООО Поставщик", "inn": "7709998887", "kpp": "770901001"}
        },
        encoding="utf-8",
    )
    assert "ВерсияФормата=1.03" in exported
    assert "Кодировка=UTF-8" in exported
    assert "Сумма=5000.25" in exported
    reparsed = parse_1c_bank_exchange(exported.encode("utf-8"))
    assert len(reparsed.documents) == 1
    assert reparsed.documents[0].amount_minor == MinorMoney(5000_2500)


@pytest.mark.unit
def test_export_and_parse_upd_503_xml_vat_rates_kiz_and_osu() -> None:
    doc_payload = {
        "id": str(uuid4()),
        "doc_number": "UPD-503-1",
        "moment": datetime(2026, 12, 10, 12, 0, tzinfo=UTC),
        "organization_name": "ООО Продавец",
        "organization_inn": "7707000001",
        "organization_kpp": "770701001",
        "counterparty_name": "ООО Покупатель",
        "counterparty_inn": "7708000002",
        "counterparty_kpp": "770801001",
        "vat_enabled": True,
        "vat_included": True,
        "positions": [
            {
                "assortment_name": "Товар КИЗ (НДС 5%)",
                "quantity": "2",
                "price_minor": 105_0000,
                "vat_rate": 5,
                "tracking_codes": ["010460000000000121ABC", "010460000000000121DEF"],
            },
            {
                "assortment_name": "Товар ОСУ (НДС 22%)",
                "quantity": "10",
                "price_minor": 122_0000,
                "vat_rate": 22,
                "gtin": "4600000000002",
                "osu_mode": True,
            },
        ],
    }
    filename, xml_bytes = export_upd_503_xml(doc_payload, can_view_cost=False)
    assert filename.startswith("ON_NSCHFDOPPR_7708000002_7707000001_20261210_")
    assert filename.endswith(".xml")
    xml_str = xml_bytes.decode("utf-8")
    assert 'ВерсФорм="5.03"' in xml_str
    assert 'КНД="1115131"' in xml_str
    assert "<КИЗ>010460000000000121ABC</КИЗ>" in xml_str
    assert "<ГТИН>04600000000002</ГТИН>" in xml_str
    assert "<КолВедМарк>10</КолВедМарк>" in xml_str

    parsed = parse_upd_503_xml(xml_bytes)
    assert parsed.format_version == "5.03"
    assert parsed.doc_number == "UPD-503-1"
    assert parsed.seller_inn == "7707000001"
    assert parsed.buyer_inn == "7708000002"
    assert len(parsed.items) == 2
    assert parsed.items[0].vat_rate == 5
    assert parsed.items[0].tracking_codes == [
        "010460000000000121ABC",
        "010460000000000121DEF",
    ]
    assert parsed.items[1].vat_rate == 22
    assert parsed.items[1].gtin == "04600000000002"
    assert parsed.items[1].osu_qty == Decimal("10")
