"""Marketplace protocol adapters (Ozon, WB, Yandex Market), Token Bucket & Reconciliation."""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import UTC, datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import quote

import httpx
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from bormosklad.core.db import tenant_tx
from bormosklad.core.money import MinorMoney, decimal_to_minor
from bormosklad.modules.integrations.marketplaces.state_table import (
    DirtySyncItem,
    claim_dirty_sync_batch,
    mark_sync_cooldown,
    mark_sync_success,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool


class SyncBatchResult(BaseModel):
    succeeded: list[DirtySyncItem] = Field(default_factory=list)
    failed: list[tuple[DirtySyncItem, str]] = Field(default_factory=list)


class MarketplaceOrderLine(BaseModel):
    external_sku: str
    quantity: Decimal
    price_minor: MinorMoney = MinorMoney(0)


class MarketplaceOrder(BaseModel):
    external_order_id: str
    doc_number: str
    moment: datetime
    lines: list[MarketplaceOrderLine] = Field(default_factory=list)


class MarketplaceRealizationLine(BaseModel):
    external_sku: str
    qty_sold: Decimal
    qty_returned: Decimal = Decimal("0")
    gross_sales_minor: MinorMoney
    commission_minor: MinorMoney
    logistics_minor: MinorMoney = MinorMoney(0)


class TokenBucket:
    """Thread-safe Token Bucket rate limiter for marketplace API calls."""

    def __init__(self, *, capacity: int = 10, refill_per_sec: int = 5) -> None:
        self.capacity = capacity
        self.refill_per_sec = refill_per_sec
        self._tokens = capacity
        self._last_ns = time.monotonic_ns()
        self._lock = threading.Lock()

    def try_acquire(self, tokens: int = 1) -> bool:
        with self._lock:
            now_ns = time.monotonic_ns()
            elapsed_ms = (now_ns - self._last_ns) // 1_000_000
            refill = (elapsed_ms * self.refill_per_sec) // 1_000
            if refill > 0:
                self._tokens = min(self.capacity, self._tokens + int(refill))
                self._last_ns = now_ns
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False


class MarketplaceAdapter(Protocol):
    provider: str

    async def push_stocks(self, items: Sequence[DirtySyncItem]) -> SyncBatchResult: ...

    async def fetch_stocks(self, external_skus: Sequence[str]) -> dict[str, int]: ...

    async def fetch_new_orders(self, since: datetime | None = None) -> list[MarketplaceOrder]: ...

    async def fetch_realization_report(
        self, date_from: datetime, date_to: datetime
    ) -> list[MarketplaceRealizationLine]: ...


class InMemoryStubAdapter:
    """Deterministic stub/mock adapter for Ozon, Wildberries, and Yandex Market."""

    def __init__(self, provider: str) -> None:
        self.provider = provider
        self.storefront: dict[str, int] = {}
        self.push_calls: int = 0
        self.orders: list[MarketplaceOrder] = []
        self.realization_lines: list[MarketplaceRealizationLine] = []

    async def push_stocks(self, items: Sequence[DirtySyncItem]) -> SyncBatchResult:
        self.push_calls += 1
        succeeded: list[DirtySyncItem] = []
        for item in items:
            self.storefront[item.external_sku] = item.target_qty
            succeeded.append(item)
        return SyncBatchResult(succeeded=succeeded, failed=[])

    async def fetch_stocks(self, external_skus: Sequence[str]) -> dict[str, int]:
        return {sku: self.storefront.get(sku, 0) for sku in external_skus}

    async def fetch_new_orders(self, since: datetime | None = None) -> list[MarketplaceOrder]:
        if since is None:
            return list(self.orders)
        return [o for o in self.orders if o.moment >= since]

    async def fetch_realization_report(
        self,
        date_from: datetime,  # noqa: ARG002
        date_to: datetime,  # noqa: ARG002
    ) -> list[MarketplaceRealizationLine]:
        return list(self.realization_lines)


def parse_retry_after(raw: str | None) -> float:
    if not raw or not raw.strip():
        return 1.0
    s = raw.strip()
    try:
        return min(5.0, max(0.05, float(s)))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        delta = (dt.astimezone(UTC) - datetime.now(UTC)).total_seconds()
        return min(5.0, max(0.05, delta))
    except (TypeError, ValueError):
        return 1.0


_parse_retry_after = parse_retry_after


async def _request_with_retry_after(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    json: Any = None,
    params: dict[str, Any] | None = None,
    max_retries: int = 2,
) -> httpx.Response:
    for attempt in range(max_retries + 1):
        resp = await client.request(method, url, headers=headers, json=json, params=params)
        if resp.status_code == 429 and attempt < max_retries:
            retry_sec = _parse_retry_after(resp.headers.get("Retry-After"))
            await asyncio.sleep(retry_sec)
            continue
        return resp
    raise RuntimeError("Exceeded max retries")


class OzonHttpAdapter:
    """Ozon Seller API adapter (`POST /v2/products/stocks`, max 100 items/request)."""

    provider = "ozon"

    def __init__(
        self,
        *,
        client_id: str,
        api_key: str,
        base_url: str = "https://api-seller.ozon.ru",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.client_id = client_id
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._client = client

    async def push_stocks(self, items: Sequence[DirtySyncItem]) -> SyncBatchResult:
        succeeded: list[DirtySyncItem] = []
        failed: list[tuple[DirtySyncItem, str]] = []
        headers = {"Client-Id": self.client_id, "Api-Key": self.api_key}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=15.0)
        try:
            for i in range(0, len(items), 100):
                chunk = items[i : i + 100]
                payload = {
                    "stocks": [
                        {
                            "offer_id": it.external_sku,
                            "stock": it.target_qty,
                            **(
                                {"warehouse_id": int(it.external_warehouse_id)}
                                if it.external_warehouse_id and it.external_warehouse_id.isdigit()
                                else {}
                            ),
                        }
                        for it in chunk
                    ]
                }
                try:
                    resp = await _request_with_retry_after(
                        http,
                        "POST",
                        f"{self.base_url}/v2/products/stocks",
                        headers=headers,
                        json=payload,
                    )
                    if resp.status_code >= 400:
                        err = f"Ozon HTTP {resp.status_code}"
                        failed.extend((it, err) for it in chunk)
                        continue
                    data: dict[str, Any] = resp.json()
                    res_by_offer = {str(r.get("offer_id", "")): r for r in data.get("result", [])}
                    for it in chunk:
                        entry = res_by_offer.get(it.external_sku)
                        if entry and entry.get("errors"):
                            failed.append((it, str(entry["errors"])))
                        else:
                            succeeded.append(it)
                except httpx.HTTPError as exc:
                    failed.extend((it, str(exc)) for it in chunk)
        finally:
            if own:
                await http.aclose()
        return SyncBatchResult(succeeded=succeeded, failed=failed)

    async def fetch_stocks(self, external_skus: Sequence[str]) -> dict[str, int]:
        out: dict[str, int] = {sku: 0 for sku in external_skus}
        if not external_skus:
            return out
        headers = {"Client-Id": self.client_id, "Api-Key": self.api_key}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=15.0)
        try:
            for i in range(0, len(external_skus), 1000):
                chunk = list(external_skus[i : i + 1000])
                resp = await _request_with_retry_after(
                    http,
                    "POST",
                    f"{self.base_url}/v4/product/info/stocks",
                    headers=headers,
                    json={"filter": {"offer_id": chunk, "visibility": "ALL"}, "limit": 1000},
                )
                if resp.status_code >= 400:
                    raise RuntimeError(f"Ozon fetch_stocks failed with HTTP {resp.status_code}")
                data: dict[str, Any] = resp.json()
                items = data.get("items") or data.get("result", {}).get("items", [])
                for entry in items:
                    offer_id = str(entry.get("offer_id", ""))
                    if offer_id not in out:
                        continue
                    total = 0
                    for st in entry.get("stocks", []):
                        total += max(0, int(st.get("present", 0)) - int(st.get("reserved", 0)))
                    out[offer_id] = total
        finally:
            if own:
                await http.aclose()
        return out

    async def fetch_new_orders(self, since: datetime | None = None) -> list[MarketplaceOrder]:
        headers = {"Client-Id": self.client_id, "Api-Key": self.api_key}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=15.0)
        flt: dict[str, Any] = {"status": "awaiting_packaging"}
        if since is not None:
            flt["since"] = since.astimezone(UTC).isoformat()
        try:
            orders: list[MarketplaceOrder] = []
            offset = 0
            max_pages = 50
            for _ in range(max_pages):
                resp = await _request_with_retry_after(
                    http,
                    "POST",
                    f"{self.base_url}/v3/posting/fbs/list",
                    headers=headers,
                    json={"dir": "ASC", "filter": flt, "limit": 100, "offset": offset},
                )
                if resp.status_code >= 400:
                    raise RuntimeError(f"Ozon fetch_new_orders failed with HTTP {resp.status_code}")
                data: dict[str, Any] = resp.json()
                result = data.get("result", {})
                postings = result.get("postings", [])
                if not postings:
                    break
                for p in postings:
                    lines = [
                        MarketplaceOrderLine(
                            external_sku=str(pr.get("offer_id") or pr.get("sku", "")),
                            quantity=Decimal(str(pr.get("quantity", 1))),
                            price_minor=decimal_to_minor(Decimal(str(pr.get("price", "0")))),
                        )
                        for pr in p.get("products", [])
                    ]
                    orders.append(
                        MarketplaceOrder(
                            external_order_id=str(p["posting_number"]),
                            doc_number=f"OZ-{p['posting_number']}",
                            moment=datetime.now(UTC),
                            lines=lines,
                        )
                    )
                if not result.get("has_next") or len(postings) < 100:
                    break
                offset += len(postings)
            return orders
        finally:
            if own:
                await http.aclose()

    async def fetch_realization_report(
        self,
        date_from: datetime,  # noqa: ARG002
        date_to: datetime,
    ) -> list[MarketplaceRealizationLine]:
        headers = {"Client-Id": self.client_id, "Api-Key": self.api_key}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=20.0)
        try:
            resp = await _request_with_retry_after(
                http,
                "POST",
                f"{self.base_url}/v2/finance/realization",
                headers=headers,
                json={"month": date_to.month, "year": date_to.year},
            )
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"Ozon fetch_realization_report failed with HTTP {resp.status_code}"
                )
            data: dict[str, Any] = resp.json()
            rows = data.get("result", {}).get("rows", [])
            out: list[MarketplaceRealizationLine] = []
            for r in rows:
                raw_item = r.get("item")
                item: dict[str, Any] = (
                    cast("dict[str, Any]", raw_item) if isinstance(raw_item, dict) else {}
                )
                sku = str(item.get("offer_id") or item.get("sku") or r.get("offer_id") or "")
                qty_sold = Decimal(str(r.get("delivery_commission", {}).get("quantity", 1)))
                qty_ret = Decimal(str(r.get("return_commission", {}).get("quantity", 0)))
                gross = decimal_to_minor(
                    Decimal(str(r.get("delivery_commission", {}).get("amount", "0")))
                )
                comm = decimal_to_minor(
                    Decimal(str(r.get("commission_ratio", "0")))
                    * Decimal(str(r.get("delivery_commission", {}).get("amount", "0")))
                    / Decimal("100")
                )
                out.append(
                    MarketplaceRealizationLine(
                        external_sku=sku,
                        qty_sold=qty_sold,
                        qty_returned=qty_ret,
                        gross_sales_minor=gross,
                        commission_minor=comm,
                    )
                )
            return out
        finally:
            if own:
                await http.aclose()


class WildberriesHttpAdapter:
    """Wildberries Marketplace API adapter (`PUT /api/v3/stocks/{warehouseId}`, max 1000/req)."""

    provider = "wildberries"

    def __init__(
        self,
        *,
        api_token: str,
        warehouse_id: str,
        base_url: str = "https://marketplace-api.wildberries.ru",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.api_token = api_token
        self.warehouse_id = warehouse_id
        self.base_url = base_url.rstrip("/")
        self._client = client

    async def push_stocks(self, items: Sequence[DirtySyncItem]) -> SyncBatchResult:
        succeeded: list[DirtySyncItem] = []
        failed: list[tuple[DirtySyncItem, str]] = []
        headers = {"Authorization": self.api_token}
        by_wh: dict[str, list[DirtySyncItem]] = {}
        for it in items:
            wh_key = it.external_warehouse_id or self.warehouse_id
            by_wh.setdefault(wh_key, []).append(it)
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=15.0)
        try:
            for wh_id, wh_items in by_wh.items():
                for i in range(0, len(wh_items), 1000):
                    chunk = wh_items[i : i + 1000]
                    payload = {
                        "stocks": [
                            {"sku": it.external_sku, "amount": it.target_qty} for it in chunk
                        ]
                    }
                    try:
                        resp = await _request_with_retry_after(
                            http,
                            "PUT",
                            f"{self.base_url}/api/v3/stocks/{quote(str(wh_id), safe='')}",
                            headers=headers,
                            json=payload,
                        )
                        if resp.status_code >= 400:
                            failed.extend((it, f"WB HTTP {resp.status_code}") for it in chunk)
                        else:
                            succeeded.extend(chunk)
                    except httpx.HTTPError as exc:
                        failed.extend((it, str(exc)) for it in chunk)
        finally:
            if own:
                await http.aclose()
        return SyncBatchResult(succeeded=succeeded, failed=failed)

    async def fetch_stocks(self, external_skus: Sequence[str]) -> dict[str, int]:
        out: dict[str, int] = {sku: 0 for sku in external_skus}
        if not external_skus:
            return out
        headers = {"Authorization": self.api_token}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=15.0)
        try:
            for i in range(0, len(external_skus), 1000):
                chunk = list(external_skus[i : i + 1000])
                resp = await _request_with_retry_after(
                    http,
                    "POST",
                    f"{self.base_url}/api/v3/stocks/{quote(str(self.warehouse_id), safe='')}",
                    headers=headers,
                    json={"skus": chunk},
                )
                if resp.status_code >= 400:
                    raise RuntimeError(
                        f"Wildberries fetch_stocks failed with HTTP {resp.status_code}"
                    )
                data: dict[str, Any] = resp.json()
                for entry in data.get("stocks", []):
                    sku = str(entry.get("sku", ""))
                    if sku in out:
                        out[sku] = int(entry.get("amount", 0))
        finally:
            if own:
                await http.aclose()
        return out

    async def fetch_new_orders(self, since: datetime | None = None) -> list[MarketplaceOrder]:
        headers = {"Authorization": self.api_token}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=15.0, follow_redirects=False)
        orders: list[MarketplaceOrder] = []
        cursor_next: int | str = 0
        max_pages = 50
        try:
            for _page in range(max_pages):
                params: dict[str, Any] = {"limit": 100, "next": cursor_next}
                if since is not None:
                    params["dateFrom"] = int(since.timestamp())
                resp = await _request_with_retry_after(
                    http,
                    "GET",
                    f"{self.base_url}/api/v3/orders/new",
                    headers=headers,
                    params=params,
                )
                if resp.status_code >= 400:
                    raise RuntimeError(
                        f"Wildberries fetch_new_orders failed with HTTP {resp.status_code}"
                    )
                data: dict[str, Any] = resp.json()
                page_orders = data.get("orders", [])
                if not page_orders:
                    break
                for o in page_orders:
                    price_kopeks = int(o.get("convertedPrice", o.get("price", 0)))
                    orders.append(
                        MarketplaceOrder(
                            external_order_id=str(o["id"]),
                            doc_number=f"WB-{o['id']}",
                            moment=datetime.now(UTC),
                            lines=[
                                MarketplaceOrderLine(
                                    external_sku=str(o.get("article") or o.get("nmId", "")),
                                    quantity=Decimal("1"),
                                    price_minor=MinorMoney(price_kopeks * 100),
                                )
                            ],
                        )
                    )
                new_next = data.get("next")
                if not new_next or new_next == cursor_next or len(page_orders) < 100:
                    break
                cursor_next = new_next
            return orders
        finally:
            if own:
                await http.aclose()

    async def fetch_realization_report(
        self, date_from: datetime, date_to: datetime
    ) -> list[MarketplaceRealizationLine]:
        headers = {"Authorization": self.api_token}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=20.0)
        try:
            resp = await _request_with_retry_after(
                http,
                "GET",
                f"{self.base_url}/api/v5/supplier/reportDetailByPeriod",
                headers=headers,
                params={
                    "dateFrom": date_from.astimezone(UTC).strftime("%Y-%m-%d"),
                    "dateTo": date_to.astimezone(UTC).strftime("%Y-%m-%d"),
                },
            )
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"Wildberries fetch_realization_report failed with HTTP {resp.status_code}"
                )
            rows: list[dict[str, Any]] = resp.json()
            out: list[MarketplaceRealizationLine] = []
            for r in rows:
                sku = str(r.get("sa_name") or r.get("nm_id") or "")
                qty_sold = Decimal(str(r.get("quantity", 0)))
                gross = decimal_to_minor(Decimal(str(r.get("retail_amount", "0"))))
                ppvz_for_pay = decimal_to_minor(Decimal(str(r.get("ppvz_for_pay", "0"))))
                comm = MinorMoney(max(0, int(gross) - int(ppvz_for_pay)))
                logistics = decimal_to_minor(Decimal(str(r.get("delivery_rub", "0"))))
                if qty_sold > 0:
                    out.append(
                        MarketplaceRealizationLine(
                            external_sku=sku,
                            qty_sold=qty_sold,
                            gross_sales_minor=gross,
                            commission_minor=comm,
                            logistics_minor=logistics,
                        )
                    )
            return out
        finally:
            if own:
                await http.aclose()


class YandexMarketHttpAdapter:
    """Yandex Market Partner API adapter (`PUT /campaigns/{campaignId}/offers/stocks`)."""

    provider = "yandex_market"

    def __init__(
        self,
        *,
        oauth_token: str,
        campaign_id: str,
        base_url: str = "https://api.partner.market.yandex.ru",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.oauth_token = oauth_token
        self.campaign_id = campaign_id
        self.base_url = base_url.rstrip("/")
        self._client = client

    async def push_stocks(self, items: Sequence[DirtySyncItem]) -> SyncBatchResult:
        succeeded: list[DirtySyncItem] = []
        failed: list[tuple[DirtySyncItem, str]] = []
        headers = {"Authorization": f"Bearer {self.oauth_token}"}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=15.0)
        try:
            updated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            for i in range(0, len(items), 500):
                chunk = items[i : i + 500]
                payload = {
                    "skus": [
                        {
                            "sku": it.external_sku,
                            "items": [
                                {"count": it.target_qty, "type": "FIT", "updatedAt": updated_at}
                            ],
                        }
                        for it in chunk
                    ]
                }
                try:
                    cid_q = quote(str(self.campaign_id), safe="")
                    resp = await _request_with_retry_after(
                        http,
                        "PUT",
                        f"{self.base_url}/campaigns/{cid_q}/offers/stocks",
                        headers=headers,
                        json=payload,
                    )
                    if resp.status_code >= 400:
                        failed.extend((it, f"YM HTTP {resp.status_code}") for it in chunk)
                    else:
                        succeeded.extend(chunk)
                except httpx.HTTPError as exc:
                    failed.extend((it, str(exc)) for it in chunk)
        finally:
            if own:
                await http.aclose()
        return SyncBatchResult(succeeded=succeeded, failed=failed)

    async def fetch_stocks(self, external_skus: Sequence[str]) -> dict[str, int]:
        out: dict[str, int] = {sku: 0 for sku in external_skus}
        if not external_skus:
            return out
        headers = {"Authorization": f"Bearer {self.oauth_token}"}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=15.0)
        try:
            for i in range(0, len(external_skus), 500):
                chunk = list(external_skus[i : i + 500])
                cid_q = quote(str(self.campaign_id), safe="")
                resp = await _request_with_retry_after(
                    http,
                    "POST",
                    f"{self.base_url}/campaigns/{cid_q}/offers/stocks",
                    headers=headers,
                    json={"skus": chunk},
                )
                if resp.status_code >= 400:
                    raise RuntimeError(
                        f"YandexMarket fetch_stocks failed with HTTP {resp.status_code}"
                    )
                data: dict[str, Any] = resp.json()
                skus_list = data.get("result", {}).get("skus") or data.get("skus", [])
                for entry in skus_list:
                    sku = str(entry.get("sku", ""))
                    if sku not in out:
                        continue
                    fit_sum = sum(
                        int(st.get("count", 0))
                        for st in entry.get("items", [])
                        if st.get("type", "FIT") == "FIT"
                    )
                    out[sku] = fit_sum
        finally:
            if own:
                await http.aclose()
        return out

    async def fetch_new_orders(self, since: datetime | None = None) -> list[MarketplaceOrder]:
        headers = {"Authorization": f"Bearer {self.oauth_token}"}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=15.0)
        cid_q = quote(str(self.campaign_id), safe="")
        params: dict[str, Any] = {"status": "PROCESSING"}
        if since is not None:
            params["fromDate"] = since.astimezone(UTC).strftime("%d-%m-%Y")
        try:
            orders: list[MarketplaceOrder] = []
            page_token: str | None = None
            max_pages = 50
            for _ in range(max_pages):
                req_params = dict(params)
                if page_token is not None:
                    req_params["page_token"] = page_token
                resp = await _request_with_retry_after(
                    http,
                    "GET",
                    f"{self.base_url}/campaigns/{cid_q}/orders",
                    headers=headers,
                    params=req_params,
                )
                if resp.status_code >= 400:
                    raise RuntimeError(
                        f"YandexMarket fetch_new_orders failed with HTTP {resp.status_code}"
                    )
                data: dict[str, Any] = resp.json()
                page_orders = data.get("orders", [])
                for o in page_orders:
                    lines = [
                        MarketplaceOrderLine(
                            external_sku=str(it.get("offerId", "")),
                            quantity=Decimal(str(it.get("count", 1))),
                            price_minor=decimal_to_minor(Decimal(str(it.get("price", "0")))),
                        )
                        for it in o.get("items", [])
                    ]
                    orders.append(
                        MarketplaceOrder(
                            external_order_id=str(o["id"]),
                            doc_number=f"YM-{o['id']}",
                            moment=datetime.now(UTC),
                            lines=lines,
                        )
                    )
                next_token = data.get("paging", {}).get("nextPageToken")
                if not next_token or next_token == page_token:
                    break
                page_token = str(next_token)
            return orders
        finally:
            if own:
                await http.aclose()

    async def fetch_realization_report(
        self, date_from: datetime, date_to: datetime
    ) -> list[MarketplaceRealizationLine]:
        headers = {"Authorization": f"Bearer {self.oauth_token}"}
        own = self._client is None
        http = self._client or httpx.AsyncClient(timeout=20.0)
        cid_q = quote(str(self.campaign_id), safe="")
        try:
            resp = await _request_with_retry_after(
                http,
                "POST",
                f"{self.base_url}/campaigns/{cid_q}/stats/orders",
                headers=headers,
                json={
                    "dateFrom": date_from.astimezone(UTC).strftime("%Y-%m-%d"),
                    "dateTo": date_to.astimezone(UTC).strftime("%Y-%m-%d"),
                },
            )
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"YandexMarket fetch_realization_report failed with HTTP {resp.status_code}"
                )
            data: dict[str, Any] = resp.json()
            orders = data.get("result", {}).get("orders", [])
            out: list[MarketplaceRealizationLine] = []
            for o in orders:
                for it in o.get("items", []):
                    sku = str(it.get("offerId") or "")
                    qty = Decimal(str(it.get("count", 1)))
                    gross = decimal_to_minor(Decimal(str(it.get("price", "0"))))
                    comm = decimal_to_minor(Decimal(str(it.get("commission", "0"))))
                    out.append(
                        MarketplaceRealizationLine(
                            external_sku=sku,
                            qty_sold=qty,
                            gross_sales_minor=gross,
                            commission_minor=comm,
                        )
                    )
            return out
        finally:
            if own:
                await http.aclose()


async def sync_channel_batch(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    channel_id: UUID,
    adapter: MarketplaceAdapter,
    *,
    bucket: TokenBucket | None = None,
) -> int:
    """Two-phase sync: Claim (tx1) -> HTTP push (no DB tx) -> Ack/Cooldown (tx2)."""
    if bucket is not None and not bucket.try_acquire():
        return 0

    async with tenant_tx(pool, tenant_id) as conn:
        items = await claim_dirty_sync_batch(conn, tenant_id, channel_id)
    if not items:
        return 0

    try:
        result = await adapter.push_stocks(items)
    except Exception as exc:
        async with tenant_tx(pool, tenant_id) as conn:
            await mark_sync_cooldown(conn, tenant_id, channel_id, items, str(exc))
        return 0

    async with tenant_tx(pool, tenant_id) as conn:
        if result.succeeded:
            await mark_sync_success(conn, tenant_id, channel_id, result.succeeded)
        for failed_item, err_msg in result.failed:
            await mark_sync_cooldown(conn, tenant_id, channel_id, [failed_item], err_msg)
    return len(result.succeeded)


async def reconcile_channel(
    pool: AsyncConnectionPool[AsyncConnection],
    tenant_id: UUID,
    channel_id: UUID,
    adapter: MarketplaceAdapter,
) -> int:
    """Hourly reconciliation: Read (tx1) -> HTTP fetch (no DB tx) -> Bump (tx2)."""
    async with tenant_tx(pool, tenant_id) as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT warehouse_id, assortment_id, external_sku, target_qty
            FROM stock_sync_state
            WHERE tenant_id = %s AND channel_id = %s
            """,
            (tenant_id, channel_id),
        )
        rows = await cur.fetchall()
    if not rows:
        return 0

    remote = await adapter.fetch_stocks([str(r["external_sku"]) for r in rows])
    mismatched = [
        (r["warehouse_id"], r["assortment_id"])
        for r in rows
        if remote.get(str(r["external_sku"]), -1) != int(r["target_qty"])
    ]
    if not mismatched:
        return 0

    async with tenant_tx(pool, tenant_id) as conn:
        wh_ids = [wh_id for wh_id, _ in mismatched]
        assort_ids = [a_id for _, a_id in mismatched]
        await conn.execute(
            """
            UPDATE stock_sync_state AS s
            SET version = s.version + 1, updated_at = NOW()
            FROM unnest(%s::uuid[], %s::uuid[]) AS v(wh_id, a_id)
            WHERE s.tenant_id = %s
              AND s.channel_id = %s
              AND s.warehouse_id = v.wh_id
              AND s.assortment_id = v.a_id
            """,
            (wh_ids, assort_ids, tenant_id, channel_id),
        )
    return len(mismatched)
