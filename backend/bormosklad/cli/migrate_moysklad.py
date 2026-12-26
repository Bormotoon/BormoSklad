"""CLI migrator `bormosklad-migrate` from cloud MoySklad Remap 1.2 to BormoSklad."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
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
    store_key: str = "",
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
    sync_seed = f"{store_key}:{batch_index}" if store_key else str(batch_index)
    name_suffix = f"{store_key[:8]}-{batch_index:04d}" if store_key else f"{batch_index:04d}"
    return {
        "name": f"OPENING-ENTER-{name_suffix}",
        "applicable": True,
        "organization": {"meta": organization_meta},
        "store": {"meta": store_meta},
        "syncId": str(deterministic_sync_id("opening_enter", sync_seed)),
        "positions": positions,
    }


def transform_entity_payload(entity_type: str, item: dict[str, Any]) -> dict[str, Any]:
    """Transform a MoySklad Remap 1.2 entity into a BormoSklad payload with deterministic syncId."""
    if entity_type == "product":
        return transform_product_payload(item)
    payload: dict[str, Any] = {
        "name": item.get("name", "Unnamed"),
        "syncId": str(deterministic_sync_id(entity_type, str(item["id"]))),
    }
    for key in (
        "code",
        "externalCode",
        "description",
        "inn",
        "kpp",
        "legalTitle",
        "legalAddress",
        "email",
        "phone",
        "article",
        "buyPrice",
        "salePrices",
        "barcodes",
        "applicable",
        "moment",
        "organization",
        "ownAgent",
        "store",
        "agent",
        "productFolder",
        "contract",
        "contractType",
        "project",
        "positions",
    ):
        if key in item and item[key] is not None:
            if key == "positions" and isinstance(item[key], dict):
                payload[key] = item[key].get("rows", [])
            else:
                payload[key] = item[key]
    return payload


def parse_bulk_response_errors(resp_json: Any) -> tuple[int, list[dict[str, Any]]]:
    """Count succeeded items and collect per-item errors from Remap 1.2 bulk responses."""
    if isinstance(resp_json, list):
        ok = 0
        errs: list[dict[str, Any]] = []
        for idx, entry in enumerate(cast("list[Any]", resp_json)):
            if isinstance(entry, dict):
                entry_dict = cast("dict[str, Any]", entry)
                if entry_dict.get("errors"):
                    errs.append({"index": idx, "errors": entry_dict["errors"]})
                    continue
            ok += 1
        return ok, errs
    if isinstance(resp_json, dict):
        resp_dict = cast("dict[str, Any]", resp_json)
        if resp_dict.get("errors"):
            return 0, [{"index": 0, "errors": resp_dict["errors"]}]
    return 1, []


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
        self.id_map: dict[tuple[str, str], str] = {}
        self.completed_stages: set[str] = set()

    def _rewrite_meta_ref(self, ref: Any) -> Any:
        if not isinstance(ref, dict):
            return ref
        ref_d: dict[str, Any] = cast("dict[str, Any]", ref)
        meta = ref_d.get("meta")
        if not isinstance(meta, dict):
            return ref_d
        meta_d: dict[str, Any] = cast("dict[str, Any]", meta)
        href = str(meta_d.get("href") or "")
        entity_type = str(meta_d.get("type") or "")
        if not href:
            return ref_d
        src_id = href.rstrip("/").rsplit("/", 1)[-1]
        mapped_id = self.id_map.get((entity_type, src_id))
        if mapped_id is None:
            for (et, sid), tid in self.id_map.items():
                if sid == src_id and entity_type in ("", "assortment", et):
                    mapped_id = tid
                    entity_type = et
                    break
        if mapped_id is not None:
            new_meta = dict(meta_d)
            new_meta["href"] = (
                f"{self.target_base_url}/api/remap/1.2/entity/{entity_type}/{mapped_id}"
            )
            new_ref = dict(ref_d)
            new_ref["meta"] = new_meta
            return new_ref
        return ref_d

    def _rewrite_payload_refs(self, payload: dict[str, Any]) -> dict[str, Any]:
        out = dict(payload)
        for key in (
            "organization",
            "ownAgent",
            "store",
            "agent",
            "productFolder",
            "contract",
            "project",
        ):
            if key in out:
                out[key] = self._rewrite_meta_ref(out[key])
        if isinstance(out.get("positions"), list):
            new_positions: list[Any] = []
            for pos in cast("list[Any]", out["positions"]):
                if isinstance(pos, dict):
                    pd = dict(cast("dict[str, Any]", pos))
                    if "assortment" in pd:
                        pd["assortment"] = self._rewrite_meta_ref(pd["assortment"])
                    new_positions.append(pd)
                else:
                    new_positions.append(pos)
            out["positions"] = new_positions
        return out

    def load_state(self, state_file: Path) -> None:
        if not state_file.is_file():
            return
        data = json.loads(state_file.read_text(encoding="utf-8"))
        for k, v in data.get("id_map", {}).items():
            if ":" in k:
                et, sid = k.split(":", 1)
                self.id_map[(et, sid)] = str(v)
        self.completed_stages = set(data.get("completed_stages", []))

    def save_state(self, state_file: Path) -> None:
        payload = {
            "id_map": {f"{et}:{sid}": tid for (et, sid), tid in self.id_map.items()},
            "completed_stages": sorted(self.completed_stages),
        }
        state_file.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")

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
                headers={
                    "Authorization": f"Bearer {self.target_token}",
                    "Accept-Encoding": "gzip",
                },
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
        self.last_errors: list[dict[str, Any]] = []
        try:
            for i in range(0, len(transformed), self.bulk_size):
                chunk = transformed[i : i + self.bulk_size]
                resp = await self._post_with_ratelimit(
                    http,
                    f"{self.target_base_url}/api/remap/1.2/entity/product",
                    chunk,
                )
                ok_cnt, errs = parse_bulk_response_errors(resp.json() if resp.content else chunk)
                migrated += ok_cnt
                self.last_errors.extend(errs)
        finally:
            if own_client:
                await http.aclose()
        return migrated

    async def migrate_entity_batch(
        self,
        entity_type: str,
        items: list[dict[str, Any]],
        *,
        client: httpx.AsyncClient | None = None,
    ) -> tuple[int, list[dict[str, Any]]]:
        if not items:
            return 0, []
        transformed = [
            self._rewrite_payload_refs(transform_entity_payload(entity_type, it)) for it in items
        ]
        own_client = client is None
        http = client or httpx.AsyncClient(timeout=30.0)
        migrated = 0
        errors: list[dict[str, Any]] = []
        try:
            for i in range(0, len(transformed), self.bulk_size):
                chunk = transformed[i : i + self.bulk_size]
                src_chunk = items[i : i + self.bulk_size]
                resp = await self._post_with_ratelimit(
                    http,
                    f"{self.target_base_url}/api/remap/1.2/entity/{entity_type}",
                    chunk,
                )
                resp_json = resp.json() if resp.content else chunk
                ok_cnt, errs = parse_bulk_response_errors(resp_json)
                if isinstance(resp_json, list):
                    for src_it, raw_tgt in zip(
                        src_chunk, cast("list[Any]", resp_json), strict=False
                    ):
                        if not isinstance(raw_tgt, dict):
                            continue
                        tgt_it = cast("dict[str, Any]", raw_tgt)
                        if tgt_it.get("id") and not tgt_it.get("errors") and src_it.get("id"):
                            self.id_map[(entity_type, str(src_it["id"]))] = str(tgt_it["id"])
                migrated += ok_cnt
                errors.extend(errs)
        finally:
            if own_client:
                await http.aclose()
        return migrated, errors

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
                        headers={
                            "Authorization": f"Bearer {self.source_token}",
                            "Accept-Encoding": "gzip",
                        },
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

    async def fetch_source_stock_bystore(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Fetch opening stock balances by store from `/report/stock/bystore`."""
        own_client = client is None
        http = client or httpx.AsyncClient(timeout=30.0)
        out: list[dict[str, Any]] = []
        offset = 0
        try:
            while True:
                resp = await http.get(
                    f"{self.source_base_url}/report/stock/bystore",
                    params={"limit": limit, "offset": offset},
                    headers={
                        "Authorization": f"Bearer {self.source_token}",
                        "Accept-Encoding": "gzip",
                    },
                )
                if resp.status_code == 404:
                    break
                resp.raise_for_status()
                rows: list[dict[str, Any]] = resp.json().get("rows", [])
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

    async def run_full_migration(
        self,
        *,
        dry_run: bool = False,
        state_file: Path | None = None,
        source_client: httpx.AsyncClient | None = None,
        target_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """Full entity + per-store opening balance + open order migration in dependency order."""
        if state_file is not None:
            self.load_state(state_file)
        entity_order_pre = [
            "currency",
            "organization",
            "store",
            "productfolder",
            "counterparty",
            "contract",
            "project",
            "product",
            "variant",
            "service",
            "bundle",
        ]
        entity_order_post = ["customerorder", "purchaseorder"]
        summary: dict[str, Any] = {"entities": {}, "errors": [], "opening_enters": 0}
        orgs: list[dict[str, Any]] = []
        stores: list[dict[str, Any]] = []

        for entity_type in entity_order_pre:
            rows = await self.fetch_source_entities(entity_type, client=source_client)
            if entity_type == "organization":
                orgs = rows
            elif entity_type == "store":
                stores = rows
            if dry_run or entity_type in self.completed_stages:
                summary["entities"][entity_type] = {"fetched": len(rows), "migrated": 0}
                continue
            migrated, errs = await self.migrate_entity_batch(
                entity_type, rows, client=target_client
            )
            summary["entities"][entity_type] = {"fetched": len(rows), "migrated": migrated}
            summary["errors"].extend(errs)
            if not errs:
                self.completed_stages.add(entity_type)
            if entity_type == "bundle" and not dry_run:
                own_b = target_client is None
                b_http = target_client or httpx.AsyncClient(timeout=30.0)
                try:
                    for b_row in rows:
                        src_bid = str(b_row.get("id") or "")
                        tgt_bid = self.id_map.get(("bundle", src_bid))
                        comps_raw: Any = b_row.get("components")
                        comp_rows: list[Any]
                        if isinstance(comps_raw, dict):
                            comps_dict = cast("dict[str, Any]", comps_raw)
                            raw_rows: Any = comps_dict.get("rows", [])
                            comp_rows = (
                                cast("list[Any]", raw_rows) if isinstance(raw_rows, list) else []
                            )
                        elif isinstance(comps_raw, list):
                            comp_rows = cast("list[Any]", comps_raw)
                        else:
                            comp_rows = []
                        if not tgt_bid or not comp_rows:
                            continue
                        rewritten_comps: list[dict[str, Any]] = []
                        for cr_raw in comp_rows:
                            if not isinstance(cr_raw, dict):
                                continue
                            cr = cast("dict[str, Any]", cr_raw)
                            a_ref: Any = cr.get("assortment")
                            if isinstance(a_ref, dict):
                                rw_ref = self._rewrite_meta_ref(cast("dict[str, Any]", a_ref))
                                rewritten_comps.append(
                                    {
                                        "quantity": str(cr.get("quantity", "1")),
                                        "assortment": rw_ref,
                                    }
                                )
                        if rewritten_comps:
                            await self._post_with_ratelimit(
                                b_http,
                                f"{self.target_base_url}/api/remap/1.2/entity/bundle/{tgt_bid}/components",
                                {"rows": rewritten_comps},
                            )
                finally:
                    if own_b:
                        await b_http.aclose()
            if state_file is not None:
                self.save_state(state_file)

        stock_rows = await self.fetch_source_stock_bystore(client=source_client)
        if (
            not dry_run
            and stock_rows
            and orgs
            and stores
            and "opening_enter" not in self.completed_stages
        ):
            org_src_id = str(orgs[0]["id"])
            org_tgt_id = self.id_map.get(
                ("organization", org_src_id),
                str(deterministic_sync_id("organization", org_src_id)),
            )
            org_meta = {
                "href": f"{self.target_base_url}/api/remap/1.2/entity/organization/{org_tgt_id}",
                "type": "organization",
            }
            default_store_id = str(stores[0]["id"])
            rows_by_store: dict[str, list[dict[str, Any]]] = {}
            for r in stock_rows:
                raw_st = r.get("storeId")
                if not raw_st and isinstance(r.get("store"), dict):
                    href = str(r["store"].get("meta", {}).get("href") or "")
                    raw_st = href.rstrip("/").rsplit("/", 1)[-1] if href else ""
                st_id = str(raw_st) if raw_st else default_store_id
                rw_row = dict(r)
                if isinstance(rw_row.get("assortment"), dict):
                    rw_row["assortment"] = self._rewrite_meta_ref(rw_row["assortment"])
                rows_by_store.setdefault(st_id, []).append(rw_row)

            own_t = target_client is None
            t_http = target_client or httpx.AsyncClient(timeout=30.0)
            try:
                for st_src_id, st_rows in rows_by_store.items():
                    st_tgt_id = self.id_map.get(
                        ("store", st_src_id),
                        str(deterministic_sync_id("store", st_src_id)),
                    )
                    store_meta = {
                        "href": f"{self.target_base_url}/api/remap/1.2/entity/store/{st_tgt_id}",
                        "type": "store",
                    }
                    for batch_idx, offset in enumerate(range(0, len(st_rows), self.bulk_size), 1):
                        ep = transform_opening_enter_payload(
                            organization_meta=org_meta,
                            store_meta=store_meta,
                            stock_rows=st_rows[offset : offset + self.bulk_size],
                            batch_index=batch_idx,
                            store_key=st_src_id,
                        )
                        if ep["positions"]:
                            await self._post_with_ratelimit(
                                t_http,
                                f"{self.target_base_url}/api/remap/1.2/entity/enter",
                                ep,
                            )
                            summary["opening_enters"] += 1
                self.completed_stages.add("opening_enter")
                if state_file is not None:
                    self.save_state(state_file)
            finally:
                if own_t:
                    await t_http.aclose()

        for entity_type in entity_order_post:
            rows = await self.fetch_source_entities(entity_type, client=source_client)
            if dry_run or entity_type in self.completed_stages:
                summary["entities"][entity_type] = {"fetched": len(rows), "migrated": 0}
                continue
            migrated, errs = await self.migrate_entity_batch(
                entity_type, rows, client=target_client
            )
            summary["entities"][entity_type] = {"fetched": len(rows), "migrated": migrated}
            summary["errors"].extend(errs)
            if not errs:
                self.completed_stages.add(entity_type)
            if state_file is not None:
                self.save_state(state_file)
        return summary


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
    parser.add_argument("--state-file", default="")
    parser.add_argument("--dry-run", action="store_true", default=False)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    source_token = str(args.source_token) or os.environ.get("MOYSKLAD_TOKEN", "")
    target_token = str(args.target_token) or os.environ.get("BORMOSKLAD_TOKEN", "")
    state_path = Path(str(args.state_file)) if args.state_file else None
    migrator = MoySkladMigrator(
        source_base_url=str(args.source_url),
        source_token=source_token,
        target_base_url=str(args.target_url),
        target_token=target_token,
        bulk_size=int(args.bulk_size),
    )
    if migrator.source_token:
        summary = asyncio.run(
            migrator.run_full_migration(dry_run=bool(args.dry_run), state_file=state_path)
        )
        print(
            f"bormosklad-migrate completed: entities={len(summary['entities'])} "
            f"opening_enters={summary['opening_enters']} errors={len(summary['errors'])} "
            f"dry_run={bool(args.dry_run)}"
        )
    else:
        print(
            f"bormosklad-migrate configured: source={migrator.source_base_url} "
            f"target={migrator.target_base_url} bulk_size={migrator.bulk_size}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
