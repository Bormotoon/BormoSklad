"""Unit tests for TODO4 Phase 5 (R4-16..R4-20)."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from decimal import Decimal

import bormosklad_core
import httpx
import orjson
import pytest

from bormosklad.cli.migrate_moysklad import MoySkladMigrator, parse_bulk_response_errors
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.integrations.commerceml.exchange import (
    MAX_COMMERCEML_XML_BYTES,
    parse_commerceml_catalog,
)
from bormosklad.modules.printing.gotenberg import GotenbergOfficeAdapter
from bormosklad.modules.reporting.olap import ClickHouseTier3Exporter
from bormosklad.modules.retail.fiscal_adapter import (
    FiscalReceiptRequest,
    HttpFiscalApi10Adapter,
    StubFiscalAdapter,
    build_tag_1260_requisites,
    sign_fiscal_payload,
)


@pytest.mark.unit
def test_r4_16_typst_pdf_renders_cyrillic_for_all_templates() -> None:
    payload = orjson.dumps(
        {
            "doc_number": "УПД-001",
            "moment": "2026-12-09T10:00:00Z",
            "organization_name": "ООО Ромашка",
            "organization_inn": "7701234567",
            "organization_kpp": "770101001",
            "counterparty_name": "ИП Иванов",
            "warehouse_name": "Склад Москва",
            "sum_minor": 1234500,
            "vat_enabled": True,
            "vat_included": True,
            "positions": [
                {
                    "assortment_name": "Кофе в зёрнах",
                    "sku": "COF-001",
                    "quantity": "2",
                    "price_minor": 617250,
                    "vat_rate": 20,
                }
            ],
        }
    ).decode("utf-8")

    pdftotext_bin = shutil.which("pdftotext")
    for tpl in ("upd", "torg12", "invoice", "act", "picking_list"):
        pdf_bytes = bormosklad_core.render_document_pdf(tpl, payload)
        assert pdf_bytes.startswith(b"%PDF-")
        if pdftotext_bin:
            with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
                f.write(pdf_bytes)
                f.flush()
                proc = subprocess.run(  # noqa: S603
                    [pdftotext_bin, f.name, "-"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                if tpl == "picking_list":
                    assert "Склад Москва" in proc.stdout
                else:
                    assert "ООО Ромашка" in proc.stdout
                assert "Кофе в зёрнах" in proc.stdout


@pytest.mark.unit
async def test_r4_16_gotenberg_office_conversion() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/forms/libreoffice/convert"
        return httpx.Response(200, content=b"%PDF-1.7\nconverted")

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client,
        GotenbergOfficeAdapter("http://gotenberg:3000", client=client) as adapter,
    ):
        pdf = await adapter.convert_office_to_pdf("template.xlsx", b"PK\x03\x04dummy")
        assert pdf.startswith(b"%PDF-")


@pytest.mark.unit
async def test_r4_17_fiscal_adapter_signature_tag1260_and_prod_guard() -> None:
    with pytest.raises(RuntimeError, match="forbidden"):
        StubFiscalAdapter(env="production")

    tags = build_tag_1260_requisites([{"req_id": "abc-123", "req_timestamp": 1700000000}])
    assert tags == [
        {
            "tag_1262": "030",
            "tag_1263": "21.11.2023",
            "tag_1264": "1944",
            "tag_1265": "UUID=abc-123&Time=1700000000",
        }
    ]

    captured_headers: dict[str, str] = {}

    def ok_handler(req: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(req.headers))
        return httpx.Response(
            200,
            json={
                "fn_number": "9999123456789012",
                "kkt_reg_number": "0001112223334445",
                "fiscal_doc_number": 42,
                "fiscal_doc_sign": "1234567890",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        adapter = HttpFiscalApi10Adapter(
            base_url="https://kkt.local",
            account_id="acc-1",
            signing_secret="secret-key",
            client=client,
        )
        res = await adapter.fiscalize(
            FiscalReceiptRequest(
                tenant_id=uuid7(),
                retail_shift_id=uuid7(),
                document_id=uuid7(),
                receipt_type="SELL",
                total_minor=MinorMoney(50000),
                marking_checks=[{"req_id": "abc", "req_timestamp": 123}],
            )
        )
        assert res.fn_number == "9999123456789012"
        assert res.fiscal_doc_number == 42
        assert captured_headers.get("x-lognex-fiscal-account-id") == "acc-1"
        assert "x-lognex-fiscal-signature" in captured_headers

    def err_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="KKT offline")

    async with httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as bad_client:
        adapter = HttpFiscalApi10Adapter(
            base_url="https://kkt.local",
            account_id="acc-1",
            signing_secret="secret",
            client=bad_client,
        )
        with pytest.raises(BormoSkladError, match="HTTP 503"):
            await adapter.fiscalize(
                FiscalReceiptRequest(
                    tenant_id=uuid7(),
                    retail_shift_id=uuid7(),
                    document_id=uuid7(),
                    receipt_type="SELL",
                    total_minor=MinorMoney(50000),
                )
            )


@pytest.mark.unit
def test_r4_18_commerceml_size_limit_and_comma_decimal() -> None:
    oversized = b"x" * (MAX_COMMERCEML_XML_BYTES + 1)
    with pytest.raises(BormoSkladError, match="maximum allowed size"):
        parse_commerceml_catalog(oversized)

    imp = (
        '<?xml version="1.0" encoding="windows-1251"?>'
        "<КоммерческаяИнформация><Каталог><Товары><Товар>"
        "<Ид>ext-1</Ид><Наименование>Чай зелёный</Наименование>"
        "<Штрихкод>4600000000001</Штрихкод>"
        "<СтавкиНалогов><СтавкаНалога><Наименование>НДС</Наименование><Ставка>20</Ставка></СтавкаНалога></СтавкиНалогов>"
        "</Товар></Товары></Каталог></КоммерческаяИнформация>"
    ).encode("windows-1251")
    off = (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<КоммерческаяИнформация><ПакетПредложений><Предложения><Предложение>"
        "<Ид>ext-1</Ид><Количество>12,50</Количество>"
        "<Цены><Цена><ЦенаЗаЕдиницу>199,90</ЦенаЗаЕдиницу></Цена></Цены>"
        "</Предложение></Предложения></ПакетПредложений></КоммерческаяИнформация>"
    ).encode()
    prods = parse_commerceml_catalog(imp, off)
    assert len(prods) == 1
    assert prods[0].name == "Чай зелёный"
    assert prods[0].quantity == Decimal("12.50")
    assert prods[0].price_minor == MinorMoney(1999000)
    assert prods[0].barcodes == ["4600000000001"]
    assert prods[0].vat_rate == 20


@pytest.mark.unit
async def test_r4_19_migrator_full_cycle_and_bulk_errors() -> None:
    ok_cnt, errs = parse_bulk_response_errors([{"id": "1"}, {"errors": [{"error": "dup"}]}])
    assert ok_cnt == 1
    assert len(errs) == 1

    seen_accept_enc: list[str] = []
    posted_paths: list[str] = []

    def source_handler(req: httpx.Request) -> httpx.Response:
        seen_accept_enc.append(req.headers.get("accept-encoding", ""))
        path = req.url.path
        if path.endswith("/entity/organization"):
            return httpx.Response(200, json={"rows": [{"id": "org-1", "name": "Org"}]})
        if path.endswith("/entity/store"):
            return httpx.Response(200, json={"rows": [{"id": "st-1", "name": "Store"}]})
        if path.endswith("/entity/product"):
            return httpx.Response(200, json={"rows": [{"id": "pr-1", "name": "Prod"}]})
        if path.endswith("/report/stock/bystore"):
            return httpx.Response(
                200,
                json={
                    "rows": [
                        {
                            "stock": 5,
                            "price": 1000,
                            "assortment": {"meta": {"href": "http://x/pr-1", "type": "product"}},
                        }
                    ]
                },
            )
        return httpx.Response(200, json={"rows": []})

    def target_handler(req: httpx.Request) -> httpx.Response:
        seen_accept_enc.append(req.headers.get("accept-encoding", ""))
        posted_paths.append(req.url.path)
        return httpx.Response(200, json=[{"id": "ok"}])

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(source_handler)) as src_cli,
        httpx.AsyncClient(transport=httpx.MockTransport(target_handler)) as tgt_cli,
    ):
        mig = MoySkladMigrator(
            source_base_url="https://ms.local/api/remap/1.2",
            source_token="src-tok",
            target_base_url="http://bs.local",
            target_token="tgt-tok",
        )
        dry_summary = await mig.run_full_migration(
            dry_run=True, source_client=src_cli, target_client=tgt_cli
        )
        assert dry_summary["entities"]["product"]["migrated"] == 0
        assert posted_paths == []

        full_summary = await mig.run_full_migration(
            dry_run=False, source_client=src_cli, target_client=tgt_cli
        )
        assert full_summary["entities"]["product"]["migrated"] == 1
        assert full_summary["opening_enters"] == 1
        assert "/api/remap/1.2/entity/enter" in posted_paths
        assert all("gzip" in enc for enc in seen_accept_enc)


@pytest.mark.unit
async def test_r4_20_clickhouse_auth_headers() -> None:
    captured: dict[str, str] = {}

    def ch_handler(req: httpx.Request) -> httpx.Response:
        captured.update(dict(req.headers))
        return httpx.Response(200, text="")

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(ch_handler)) as client,
        ClickHouseTier3Exporter(
            "http://ch.local:8123", user="olap_user", password="secret", client=client
        ) as exp,
    ):
        written = await exp.export_rows("olap_profit_mart", [{"profit_minor": 100}])
        assert written == 1
        assert captured.get("x-clickhouse-user") == "olap_user"
        assert captured.get("x-clickhouse-key") == "secret"


@pytest.mark.unit
def test_t1_5_rsa2048_in_memory_fiscal_signature() -> None:
    import base64

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    account_id = "acc-rsa-01"
    payload = b'{"documentId":"doc-1","totalMinor":50000}'
    sig_b64 = sign_fiscal_payload(account_id, payload, pem_bytes.decode("utf-8"))
    sig_bytes = base64.b64decode(sig_b64)
    private_key.public_key().verify(
        sig_bytes,
        account_id.encode("utf-8") + payload,
        padding.PKCS1v15(),
        hashes.SHA256(),
    )

    hmac_sig = sign_fiscal_payload(account_id, payload, "plain-hmac-secret")
    assert hmac_sig
    assert hmac_sig != sig_b64


def test_f6_all_5_templates_vat_and_zpl_ci28() -> None:
    import json
    import shutil
    import subprocess

    import bormosklad_core

    for bc in ("datamatrix", "gs1_128", "ean13", "price_tag"):
        zpl = bormosklad_core.build_zpl_label(
            "Тест", "0104600000000001", "100 RUB", bc, 203, 58, 40
        )
        assert zpl.startswith("^XA\n^CI28\n"), f"missing ^CI28 for {bc}: {zpl}"

    pdftotext_bin = shutil.which("pdftotext")
    for tpl in ("upd", "torg12", "invoice", "act", "picking_list"):
        no_vat = json.dumps(
            {
                "doc_number": "F6-NOVAT",
                "currency": "RUB",
                "vat_enabled": False,
                "sum_minor": 1234500,
                "positions": [
                    {
                        "name": "Товар Тест",
                        "quantity": "1",
                        "price_minor": 1234500,
                        "vat_rate": 20,
                        "uom": "шт",
                        "uom_code": "796",
                        "discount_bps": 500,
                        "tracking_codes": ["01046000999"],
                    }
                ],
            }
        )
        pdf_no_vat = bormosklad_core.render_document_pdf(tpl, no_vat)
        assert pdf_no_vat.startswith(b"%PDF-")

        if pdftotext_bin is not None:
            res = subprocess.run(  # noqa: S603
                [pdftotext_bin, "-", "-"],
                input=pdf_no_vat,
                capture_output=True,
                check=False,
            )
            txt = res.stdout.decode("utf-8", errors="replace")
            assert "796" in txt, f"{tpl} missing OKEI 796"
            if tpl in ("upd", "torg12", "invoice", "act"):
                assert "Без НДС" in txt, f"{tpl} missing Без НДС"
                assert "Сто двадцать три рубля" in txt, f"{tpl} missing amount in words"

        for rate in (5, 7, 10, 20, 22):
            with_vat = json.dumps(
                {
                    "doc_number": f"F6-{rate}",
                    "currency": "USD" if rate == 22 else "RUB",
                    "vat_enabled": True,
                    "sum_minor": 100000,
                    "positions": [
                        {
                            "name": "Item",
                            "quantity": "1",
                            "price_minor": 100000,
                            "vat_rate": rate,
                            "uom": "шт",
                            "uom_code": "796",
                            "tracking_codes": ["01046000888"],
                        }
                    ],
                }
            )
            pdf_vat = bormosklad_core.render_document_pdf(tpl, with_vat)
            assert pdf_vat.startswith(b"%PDF-")
