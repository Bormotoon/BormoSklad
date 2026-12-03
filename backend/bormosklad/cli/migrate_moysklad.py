"""CLI migrator `bormosklad-migrate` from cloud MoySklad Remap 1.2 to BormoSklad."""

from __future__ import annotations

import argparse
import asyncio
from decimal import Decimal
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
        if Decimal(str(r.get("stock", "0"))) > Decimal("0")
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
        *,
        max_retries: int = 5,
    ) -> httpx.Response:
        for attempt in range(max_retries + 1):
            resp = await client.post(
                url,
                json=payload,
                headers={"Authorization": f"Bearer {self.target_token}"},
            )
            if resp.status_code == 429:
                if attempt >= max_retries:
                    resp.raise_for_status()
                retry_ms = int(resp.headers.get("X-Lognex-Retry-After", "1000"))
                await asyncio.sleep(max(0.05, retry_ms / 1000.0))
                continue
            resp.raise_for_status()
            return resp
        raise RuntimeError("Exceeded max_retries in _post_with_ratelimit")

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

    async def fetch_source_entities(
        self,
        entity_type: str,
        *,
        client: httpx.AsyncClient | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Fetch all entities of `entity_type` from source MoySklad with 429 retry."""
        own_client = client is None
        http = client or httpx.AsyncClient(timeout=30.0)
        out: list[dict[str, Any]] = []
        offset = 0
        try:
            while True:
                resp: httpx.Response | None = None
                for attempt in range(6):
                    resp = await http.get(
                        f"{self.source_base_url}/entity/{entity_type}",
                        params={"limit": limit, "offset": offset},
                        headers={"Authorization": f"Bearer {self.source_token}"},
                    )
                    if resp.status_code == 429:
                        if attempt >= 5:
                            resp.raise_for_status()
                        retry_ms = int(resp.headers.get("X-Lognex-Retry-After", "1000"))
                        await asyncio.sleep(max(0.05, retry_ms / 1000.0))
                        continue
                    resp.raise_for_status()
                    break
                assert resp is not None
                data: dict[str, Any] = resp.json()
                rows: list[dict[str, Any]] = data.get("rows", [])
                out.extend(rows)
                if len(rows) < limit:
                    break
                offset += limit
        finally:
            if own_client:
                await http.aclose()
        return out

    async def run_catalog_migration(
        self,
        *,
        dry_run: bool = False,
        source_client: httpx.AsyncClient | None = None,
        target_client: httpx.AsyncClient | None = None,
    ) -> dict[str, int]:
        """Fetch source products and migrate them to target BormoSklad (unless dry_run=True)."""
        products = await self.fetch_source_entities("product", client=source_client)
        if dry_run:
            return {"fetched": len(products), "migrated": 0}
        migrated = await self.migrate_products_batch(products, client=target_client)
        return {"fetched": len(products), "migrated": migrated}


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bormosklad-migrate",
        description="Migrate catalog and opening balances from MoySklad Remap 1.2 to BormoSklad.",
    )
    parser.add_argument("--source-url", default="https://api.moysklad.ru/api/remap/1.2")
    parser.add_argument("--source-token", default="")
    parser.add_argument("--target-url", default="http://localhost:8000")
    parser.add_argument("--target-token", default="")
    parser.add_argument("--bulk-size", type=int, default=500)
    parser.add_argument("--dry-run", action="store_true", default=False)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    migrator = MoySkladMigrator(
        source_base_url=str(args.source_url),
        source_token=str(args.source_token),
        target_base_url=str(args.target_url),
        target_token=str(args.target_token),
        bulk_size=int(args.bulk_size),
    )
    if migrator.source_token:
        summary = asyncio.run(migrator.run_catalog_migration(dry_run=bool(args.dry_run)))
        print(
            f"bormosklad-migrate completed: fetched={summary['fetched']} "
            f"migrated={summary['migrated']} dry_run={bool(args.dry_run)}"
        )
    else:
        print(
            f"bormosklad-migrate configured: source={migrator.source_base_url} "
            f"target={migrator.target_base_url} bulk_size={migrator.bulk_size}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
