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
        res = await validate_datamatrix_permissive(
            "010460000000000121abc",
            online_client=client,
            allow_offline_structural_fallback=True,
        )
        assert res.source == "LOCAL_MODULE_FALLBACK"
        assert res.valid is True
        assert "&Inst=" in res.industry_attr_1260["1265"]

        # Fail-closed by default when neither GIS MT nor Local Module is reachable
        res_closed = await validate_datamatrix_permissive(
            "010460000000000121abc",
            online_client=client,
        )
        assert res_closed.source == "UNAVAILABLE"
        assert res_closed.valid is False


@pytest.mark.unit
async def test_f3_02_gis_mt_pp1944_and_401_no_fallback() -> None:
    """Verify PP RF 1944 checks, reqId in Tag 1265, and 401 explicit error."""
    from bormosklad.core.errors import BormoSkladError
    from bormosklad.modules.retail.marking import LocalModuleClient

    # 1. sold=True, isBlocked=True, expired expireDate -> invalid; valid item -> reqId in Tag 1265
    def pp1944_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/cdn/info"):
            return httpx.Response(200, json={"hosts": [{"host": "https://cdn1.crpt.ru"}]})
        body = request.read().decode("utf-8")
        if "SOLD" in body:
            return httpx.Response(
                200,
                json={
                    "reqId": "crpt-req-1",
                    "reqTimestamp": 1700000001234,
                    "codes": [
                        {
                            "found": True,
                            "valid": True,
                            "verified": True,
                            "realizable": True,
                            "utilised": True,
                            "sold": True,
                            "isBlocked": False,
                        }
                    ],
                },
            )
        if "BLOCKED" in body:
            return httpx.Response(
                200,
                json={
                    "reqId": "crpt-req-2",
                    "reqTimestamp": 1700000001235,
                    "codes": [
                        {
                            "found": True,
                            "valid": True,
                            "verified": True,
                            "isBlocked": True,
                        }
                    ],
                },
            )
        if "EXPIRED" in body:
            return httpx.Response(
                200,
                json={
                    "reqId": "crpt-req-3",
                    "reqTimestamp": 1700000001236,
                    "codes": [
                        {
                            "found": True,
                            "valid": True,
                            "verified": True,
                            "expireDate": "2020-01-01T00:00:00Z",
                        }
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "reqId": "crpt-ok-99",
                "reqTimestamp": 1700000009999,
                "codes": [
                    {
                        "found": True,
                        "valid": True,
                        "verified": True,
                        "realizable": True,
                        "utilised": True,
                        "sold": False,
                        "isBlocked": False,
                        "expireDate": "2099-01-01T00:00:00Z",
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(pp1944_handler)) as http:
        client = HttpGisMtClient(client=http, api_key="key-1")
        assert (await validate_datamatrix_permissive("01SOLD", online_client=client)).valid is False
        assert (
            await validate_datamatrix_permissive("01BLOCKED", online_client=client)
        ).valid is False
        assert (
            await validate_datamatrix_permissive("01EXPIRED", online_client=client)
        ).valid is False
        ok_res = await validate_datamatrix_permissive("01OK", online_client=client)
        assert ok_res.valid is True
        assert ok_res.req_id == "crpt-ok-99"
        assert "UUID=crpt-ok-99&Time=1700000009999" in ok_res.industry_attr_1260["1265"]

    # 2. 401 from GIS MT must raise BormoSkladError (NOT silent fallback)
    def auth_err_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/cdn/info"):
            return httpx.Response(200, json={"hosts": [{"host": "https://cdn1.crpt.ru"}]})
        return httpx.Response(401, json={"error": "unauthorized"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(auth_err_handler)) as http:
        client_401 = HttpGisMtClient(client=http, token="bad")
        with pytest.raises(BormoSkladError):
            await validate_datamatrix_permissive("01OK", online_client=client_401)

    # 3. LocalModuleClient Basic Auth + results[0]
    def lm_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization", "").startswith("Basic ")
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "isBlocked": False,
                        "isSold": False,
                        "inst": "lm-inst-1",
                        "version": "2.1.0",
                        "reqId": "lm-req-1",
                        "reqTimestamp": 1700000005555,
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(lm_handler)) as lm_http:
        lm = LocalModuleClient(username="u", password="p", client=lm_http)
        lm_res = await validate_datamatrix_permissive("01LM", local_client=lm)
        assert lm_res.valid is True
        assert lm_res.source == "LOCAL_MODULE_FALLBACK"
        assert (
            "UUID=lm-req-1&Time=1700000005555&Inst=lm-inst-1&Ver=2.1.0"
            in (lm_res.industry_attr_1260["1265"])
        )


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


@pytest.mark.unit
async def test_f3_03_marketplace_fetch_multi_wh_updated_at_and_retry_after() -> None:
    """Verify F3-03: WB multi-WH, YM updatedAt, HTTP-date Retry-After, fetch_stocks."""
    from bormosklad.modules.integrations.marketplaces.adapters import parse_retry_after

    assert parse_retry_after("0.05") == 0.05
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0.05
    assert parse_retry_after("invalid-header") == 1.0

    it_wh1 = DirtySyncItem(
        channel_id=uuid7(),
        warehouse_id=uuid7(),
        assortment_id=uuid7(),
        external_sku="WB-1",
        external_warehouse_id="wh-101",
        target_qty=3,
        version=1,
    )
    it_wh2 = DirtySyncItem(
        channel_id=it_wh1.channel_id,
        warehouse_id=uuid7(),
        assortment_id=uuid7(),
        external_sku="WB-2",
        external_warehouse_id="wh-202",
        target_qty=7,
        version=1,
    )

    wb_urls: list[str] = []

    def wb_handler(req: httpx.Request) -> httpx.Response:
        wb_urls.append(req.url.path)
        if req.method == "POST":
            return httpx.Response(200, json={"stocks": [{"sku": "WB-1", "amount": 4}]})
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(wb_handler)) as http:
        wb = WildberriesHttpAdapter(api_token="tok", warehouse_id="wh-default", client=http)
        res = await wb.push_stocks([it_wh1, it_wh2])
        assert len(res.succeeded) == 2
        assert "/api/v3/stocks/wh-101" in wb_urls
        assert "/api/v3/stocks/wh-202" in wb_urls
        fetched = await wb.fetch_stocks(["WB-1", "WB-MISSING"])
        assert fetched == {"WB-1": 4, "WB-MISSING": 0}

    ym_payloads: list[dict[str, object]] = []

    def ym_handler(req: httpx.Request) -> httpx.Response:
        if req.method == "PUT":
            ym_payloads.append(json.loads(req.read().decode("utf-8")))
            return httpx.Response(200, json={"status": "OK"})
        return httpx.Response(
            200,
            json={
                "result": {
                    "skus": [
                        {
                            "sku": "YM-1",
                            "items": [{"type": "FIT", "count": 9}, {"type": "DEFECT", "count": 2}],
                        }
                    ]
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ym_handler)) as http:
        ym = YandexMarketHttpAdapter(oauth_token="tok", campaign_id="77", client=http)
        await ym.push_stocks([it_wh1])
        skus_sent = ym_payloads[0]["skus"]
        assert isinstance(skus_sent, list)
        assert "updatedAt" in skus_sent[0]["items"][0]
        ym_fetched = await ym.fetch_stocks(["YM-1"])
        assert ym_fetched == {"YM-1": 9}

    def ozon_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "offer_id": "OZ-1",
                        "stocks": [{"present": 12, "reserved": 2}],
                    }
                ]
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ozon_handler)) as http:
        ozon = OzonHttpAdapter(client_id="c", api_key="k", client=http)
        assert await ozon.fetch_stocks(["OZ-1"]) == {"OZ-1": 10}


@pytest.mark.unit
async def test_marketplace_realization_report_adapters() -> None:
    from datetime import UTC, datetime
    from decimal import Decimal

    from bormosklad.core.money import MinorMoney
    from bormosklad.modules.integrations.marketplaces.adapters import (
        WildberriesHttpAdapter,
    )

    def wb_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "sa_name": "WB-SKU-1",
                    "quantity": 3,
                    "retail_amount": "3000.00",
                    "ppvz_for_pay": "2400.00",
                    "delivery_rub": "150.00",
                }
            ],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(wb_handler)) as http:
        wb = WildberriesHttpAdapter(api_token="tok", warehouse_id="1", client=http)
        lines = await wb.fetch_realization_report(
            datetime(2026, 12, 1, tzinfo=UTC),
            datetime(2026, 12, 10, tzinfo=UTC),
        )
        assert len(lines) == 1
        assert lines[0].external_sku == "WB-SKU-1"
        assert lines[0].qty_sold == Decimal("3")
        assert lines[0].gross_sales_minor == MinorMoney(3000_0000)
        assert lines[0].commission_minor == MinorMoney(600_0000)
        assert lines[0].logistics_minor == MinorMoney(150_0000)


async def test_f5_ozon_ym_wb_orders_pagination() -> None:
    import json

    import httpx

    from bormosklad.modules.integrations.marketplaces.adapters import (
        OzonHttpAdapter,
        WildberriesHttpAdapter,
        YandexMarketHttpAdapter,
    )

    # WB: 2 pages (100 + 2 orders)
    wb_calls = 0

    def wb_handler(request: httpx.Request) -> httpx.Response:
        nonlocal wb_calls
        wb_calls += 1
        if wb_calls == 1:
            orders = [{"id": i, "article": "WB-A", "convertedPrice": 10000} for i in range(1, 101)]
            return httpx.Response(200, json={"orders": orders, "next": 100})
        orders = [{"id": 101, "article": "WB-A", "convertedPrice": 10000}]
        return httpx.Response(200, json={"orders": orders, "next": 0})

    async with httpx.AsyncClient(transport=httpx.MockTransport(wb_handler)) as client:
        wb = WildberriesHttpAdapter(api_token="tok", warehouse_id="wh-1", client=client)
        wb_orders = await wb.fetch_new_orders()
        assert len(wb_orders) == 101
        assert wb_calls == 2

    # Ozon: 2 pages (100 + 1)
    oz_offsets: list[int] = []

    def oz_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        off = int(body.get("offset", 0))
        oz_offsets.append(off)
        if off == 0:
            postings = [
                {
                    "posting_number": f"OZ-{i}",
                    "products": [{"offer_id": "A", "quantity": 1, "price": "10.00"}],
                }
                for i in range(100)
            ]
            return httpx.Response(200, json={"result": {"postings": postings, "has_next": True}})
        return httpx.Response(
            200,
            json={
                "result": {
                    "postings": [
                        {
                            "posting_number": "OZ-100",
                            "products": [{"offer_id": "A", "quantity": 1, "price": "10.00"}],
                        }
                    ],
                    "has_next": False,
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(oz_handler)) as client:
        oz = OzonHttpAdapter(client_id="cid", api_key="key", client=client)
        oz_orders = await oz.fetch_new_orders()
        assert len(oz_orders) == 101
        assert oz_offsets == [0, 100]

    # YandexMarket: 2 pages via page_token
    ym_tokens: list[str | None] = []

    def ym_handler(request: httpx.Request) -> httpx.Response:
        tok = request.url.params.get("page_token")
        ym_tokens.append(tok)
        if tok is None:
            return httpx.Response(
                200,
                json={
                    "orders": [
                        {"id": 1, "items": [{"offerId": "Y1", "count": 1, "price": "20.00"}]}
                    ],
                    "paging": {"nextPageToken": "p2"},
                },
            )
        return httpx.Response(
            200,
            json={
                "orders": [{"id": 2, "items": [{"offerId": "Y2", "count": 1, "price": "20.00"}]}],
                "paging": {},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ym_handler)) as client:
        ym = YandexMarketHttpAdapter(campaign_id="123", oauth_token="tok", client=client)
        ym_orders = await ym.fetch_new_orders()
        assert len(ym_orders) == 2
        assert ym_tokens == [None, "p2"]
