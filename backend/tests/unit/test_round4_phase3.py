"""Unit tests for TODO4 Phase 3 (R4-11..R4-12)."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from bormosklad.api.remap12.filter_compiler import (
    ENTITY_ALLOWLISTS,
    compile_remap_filter,
    compile_remap_order,
)
from bormosklad.core.errors import BormoSkladError
from bormosklad.core.uuid7 import uuid7
from bormosklad.modules.iam.rbac import set_closed_period
from bormosklad.modules.integrations.marketplaces.adapters import (
    OzonHttpAdapter,
    WildberriesHttpAdapter,
    YandexMarketHttpAdapter,
)
from bormosklad.modules.retail.marking import HttpGisMtClient


@pytest.mark.unit
def test_r4_11_filter_compiler_fixes() -> None:
    # Empty filter returns [] cleanly
    assert compile_remap_filter("assortment", "") == []
    assert compile_remap_filter("assortment", "   ;  ") == []

    # Invalid UUID raises BormoSkladError(1030) instead of ValueError
    with pytest.raises(BormoSkladError) as exc_info:
        compile_remap_filter("assortment", "id=not-a-uuid")
    assert exc_info.value.code == 1030

    # isDeleted!=true compiles cleanly without raising
    clauses = compile_remap_filter("document", "isDeleted!=true")
    assert len(clauses) == 1

    # compile_remap_order handles trailing ';' and rejects bad direction
    default_col = ENTITY_ALLOWLISTS["assortment"]["id"]
    order = compile_remap_order("assortment", "name,asc;", default_col)
    assert len(order) == 1
    with pytest.raises(BormoSkladError):
        compile_remap_order("assortment", "name,sideways", default_col)


@pytest.mark.unit
async def test_r4_12_marketplace_fetch_stocks_raises_on_error() -> None:
    transport = httpx.MockTransport(lambda _req: httpx.Response(500, json={"error": "boom"}))
    async with httpx.AsyncClient(transport=transport) as client:
        ozon = OzonHttpAdapter(client_id="c", api_key="k", client=client)
        with pytest.raises(RuntimeError, match="Ozon fetch_stocks failed"):
            await ozon.fetch_stocks(["SKU-1"])

        wb = WildberriesHttpAdapter(api_token="t", warehouse_id="1", client=client)
        with pytest.raises(RuntimeError, match="Wildberries fetch_stocks failed"):
            await wb.fetch_stocks(["SKU-1"])

        ym = YandexMarketHttpAdapter(oauth_token="o", campaign_id="1", client=client)
        with pytest.raises(RuntimeError, match="YandexMarket fetch_stocks failed"):
            await ym.fetch_stocks(["SKU-1"])


@pytest.mark.unit
async def test_r4_12_gis_mt_cdn_rejects_non_https() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/cdn/info"):
            return httpx.Response(
                200,
                json={
                    "hosts": [
                        {"host": "http://evil.internal"},
                        {"host": "https://cdn01.crpt.ru"},
                    ]
                },
            )
        return httpx.Response(200, json={"codes": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        gis = HttpGisMtClient(base_url="https://markirovka.crpt.ru", token="t", client=client)
        selected = await gis._get_cdn_host(client)  # pyright: ignore[reportPrivateUsage]
        assert selected == "https://cdn01.crpt.ru"

        # If only http:// is returned, fall back to self.base_url
        def http_only(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"hosts": [{"host": "http://evil.internal"}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(http_only)) as bad_client:
            gis2 = HttpGisMtClient(
                base_url="https://markirovka.crpt.ru", token="t", client=bad_client
            )
            assert await gis2._get_cdn_host(bad_client) == "https://markirovka.crpt.ru"  # pyright: ignore[reportPrivateUsage]


@pytest.mark.unit
async def test_r4_11_set_closed_period_normalizes_naive_datetime() -> None:
    conn = MagicMock()
    conn.execute = AsyncMock()
    conn_cm = MagicMock()
    conn_cm.__aenter__ = AsyncMock(return_value=conn)
    conn_cm.__aexit__ = AsyncMock(return_value=None)
    tx_cm = MagicMock()
    tx_cm.__aenter__ = AsyncMock(return_value=None)
    tx_cm.__aexit__ = AsyncMock(return_value=None)
    conn.transaction = MagicMock(return_value=tx_cm)
    pool = MagicMock()
    pool.connection = MagicMock(return_value=conn_cm)

    naive_dt = datetime(2026, 1, 15, 12, 0, 0)  # noqa: DTZ001
    await set_closed_period(pool, uuid7(), "*", naive_dt)
    conn.execute.assert_awaited_once()
    call_args = conn.execute.await_args_list[0].args
    assert call_args[1][2].endswith("+00:00")
