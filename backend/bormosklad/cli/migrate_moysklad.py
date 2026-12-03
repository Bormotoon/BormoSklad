"""CLI migrator `bormosklad-migrate` from cloud MoySklad Remap 1.2 to BormoSklad."""

from __future__ import annotations

import asyncio
import time
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import httpx


def deterministic_sync_id(source_entity_type: str, source_id: str) -> UUID:
    """Derive an idempotent UUIDv5 `syncId` from source MoySklad entity ID."""
    return uuid5(NAMESPACE_URL, f"moysklad:{source_entity_type}:{source_id}")


def transform_product_payload(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": item.get("name", "Unnamed"),
        "code": item.get("code"),
        "article": item.get("article"),
        "externalCode": item.get("externalCode"),
        "buyPrice": item.get("buyPrice"),
        "salePrices": item.get("salePrices", []),
        "barcodes": item.get("barcodes", []),
        "syncId": str(deterministic_sync_id("product", str(item["id"]))),
    }


def transform_opening_enter_payload(
    *,
    organization_meta: dict[str, Any],
    store_meta: dict[str, Any],
    stock_rows: list[dict[str, Any]],
    batch_index: int,
) -> dict[str, Any]:
    """Build an idempotent `enter` document for opening stock balances at current cost."""
    positions = [
        {
            "quantity": str(r["stock"]),
            "price": int(r.get("price", 0)),
            "assortment": {"meta": r["assortment"]["meta"]},
        }
        for r in stock_rows
        if float(r.get("stock", 0)) > 0
    ]
    return {
        "name": f"OPENING-ENTER-{batch_index:04d}",
        "applicable": True,
        "organization": {"meta": organization_meta},
        "store": {"meta": store_meta},
        "syncId": str(deterministic_sync_id("opening_enter", str(batch_index))),
        "positions": positions,
    }


class MoySkladMigrator:
    """Async rate-limit-aware migrator from MoySklad Remap 1.2 to BormoSklad."""

    def __init__(
        self,
        *,
        source_base_url: str,
        source_token: str,
        target_base_url: str,
        target_token: str,
        bulk_size: int = 500,
    ) -> None:
        self.source_base_url = source_base_url.rstrip("/")
        self.source_token = source_token
        self.target_base_url = target_base_url.rstrip("/")
        self.target_token = target_token
        self.bulk_size = min(1000, bulk_size)

    async def _post_with_ratelimit(
        self,
        client: httpx.AsyncClient,
        url: str,
        payload: Any,
    ) -> httpx.Response:
        while True:
            resp = await client.post(
                url,
                json=payload,
                headers={"Authorization": f"Bearer {self.target_token}"},
            )
            if resp.status_code == 429:
                retry_ms = int(resp.headers.get("X-Lognex-Retry-After", "1000"))
                await asyncio.sleep(max(0.05, retry_ms / 1000.0))
                continue
            resp.raise_for_status()
            return resp

    async def migrate_products_batch(
        self,
        products: list[dict[str, Any]],
        *,
        client: httpx.AsyncClient | None = None,
    ) -> int:
        if not products:
            return 0
        transformed = [transform_product_payload(p) for p in products]
        own_client = client is None
        http = client or httpx.AsyncClient(timeout=30.0)
        migrated = 0
        try:
            for i in range(0, len(transformed), self.bulk_size):
                chunk = transformed[i : i + self.bulk_size]
                await self._post_with_ratelimit(
                    http,
                    f"{self.target_base_url}/api/remap/1.2/entity/product",
                    chunk,
                )
                migrated += len(chunk)
        finally:
            if own_client:
                await http.aclose()
        return migrated


def main() -> int:
    t0 = time.monotonic()
    _ = t0
    print("bormosklad-migrate CLI ready. Use MoySkladMigrator for Remap 1.2 -> BormoSklad.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
