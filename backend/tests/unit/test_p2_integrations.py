"""Unit tests for PHASE P2 (P2-02..P2-05): Marking, Marketplaces, Vendor JWT, CommerceML."""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from bormosklad.core.errors import PermissionDeniedError
from bormosklad.core.money import MinorMoney
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.integrations.commerceml.exchange import (
    export_commerceml_catalog,
    parse_commerceml_catalog,
)
from bormosklad.modules.integrations.marketplaces.adapters import (
    OzonHttpAdapter,
    WildberriesHttpAdapter,
    YandexMarketHttpAdapter,
)
from bormosklad.modules.integrations.marketplaces.state_table import DirtySyncItem
from bormosklad.modules.integrations.vendor_api import verify_vendor_jwt_with_jti
from bormosklad.modules.retail.marking import (
    HttpGisMtClient,
    build_tag_1260,
    validate_datamatrix_permissive,
)


@pytest.mark.unit
async def test_p2_02_tag_1260_and_http_gis_mt_fallback() -> None:
    tag = build_tag_1260(req_id="req-1", req_ts_ms=1700000000000)
    assert tag["1262"] == "030"
    assert tag["1263"] == "21.11.2023"
    assert tag["1264"] == "1944"
    assert tag["1265"] == "UUID=req-1&Time=1700000000000"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/cdn/info"):
            return httpx.Response(200, json={"hosts": [{"host": "https://cdn1.crpt.ru"}]})
        return httpx.Response(503, json={"error": "unavailable"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = HttpGisMtClient(client=http)
        res = await validate_datamatrix_permissive("010460000000000121abc", online_client=client)
        assert res.source == "LOCAL_MODULE_FALLBACK"
        assert res.valid is True
        assert "&Inst=" in res.industry_attr_1260["1265"]


@pytest.mark.unit
async def test_p2_03_marketplace_http_adapters_partial_errors() -> None:
    it1 = DirtySyncItem(
        channel_id=uuid7(),
        warehouse_id=uuid7(),
        assortment_id=uuid7(),
        external_sku="SKU-1",
        external_warehouse_id="12345",
        target_qty=10,
        version=1,
    )
    it2 = DirtySyncItem(
        channel_id=it1.channel_id,
        warehouse_id=it1.warehouse_id,
        assortment_id=uuid7(),
        external_sku="SKU-2",
        external_warehouse_id="12345",
        target_qty=5,
        version=1,
    )

    def ozon_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result": [
                    {"offer_id": "SKU-1", "updated": True, "errors": []},
                    {"offer_id": "SKU-2", "updated": False, "errors": [{"code": "NOT_FOUND"}]},
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ozon_handler)) as http:
        ozon = OzonHttpAdapter(client_id="cid", api_key="key", client=http)
        res = await ozon.push_stocks([it1, it2])
        assert len(res.succeeded) == 1
        assert res.succeeded[0].external_sku == "SKU-1"
        assert len(res.failed) == 1
        assert res.failed[0][0].external_sku == "SKU-2"

    def ok_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as http:
        wb = WildberriesHttpAdapter(api_token="tok", warehouse_id="99", client=http)
        wb_res = await wb.push_stocks([it1])
        assert len(wb_res.succeeded) == 1

        ym = YandexMarketHttpAdapter(oauth_token="tok", campaign_id="77", client=http)
        ym_res = await ym.push_stocks([it1])
        assert len(ym_res.succeeded) == 1


@pytest.mark.unit
async def test_p2_04_vendor_jwt_rejects_non_hs256_alg() -> None:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).decode().rstrip("=")
    pay = base64.urlsafe_b64encode(json.dumps({"sub": "app"}).encode()).decode().rstrip("=")
    with pytest.raises(PermissionDeniedError, match="algorithm"):
        await verify_vendor_jwt_with_jti(None, f"{hdr}.{pay}.sig")  # type: ignore[arg-type]


@pytest.mark.unit
def test_p2_05_commerceml_sale_prices_and_windows1251() -> None:
    imp, off = export_commerceml_catalog(
        [
            {
                "id": "prod-1",
                "name": "Кофе",
                "article": "CF-1",
                "barcodes": [{"ean13": "4600000000012"}],
                "buy_price_minor": MinorMoney(50_0000),
                "sale_prices": [{"value": 15000}],
                "stock_qty": 7,
            }
        ]
    )
    assert "4600000000012" in imp
    assert "ТипыЦен" in off
    assert "150" in off
    assert "<Количество>7</Количество>" in off

    cp1251_imp = (
        '<?xml version="1.0" encoding="windows-1251"?>'
        '<КоммерческаяИнформация ВерсияСхемы="2.08">'
        "<Каталог><Товары><Товар><Ид>1</Ид><Наименование>Чай</Наименование></Товар>"
        "</Товары></Каталог></КоммерческаяИнформация>"
    ).encode("windows-1251")
    parsed = parse_commerceml_catalog(cp1251_imp)
    assert len(parsed) == 1
    assert parsed[0].name == "Чай"
