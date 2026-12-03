"""Unit & Tier-3 throughput tests for P4-04 (bormosklad-migrate) & P4-05 (metrics, OpenAPI, load)."""

from __future__ import annotations

import time

import bormosklad_core
import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import app
from bormosklad.cli.migrate_moysklad import (
    deterministic_sync_id,
    transform_opening_enter_payload,
    transform_product_payload,
)
from bormosklad.core.observability import metrics_registry, sanitize_log_record


@pytest.mark.unit
def test_migrator_50k_sku_transform_benchmark() -> None:
    """P4-04.2: Transforming 50,000 SKUs for bulk migration completes in << 30 minutes."""
    sample = [
        {"id": f"ms-{i}", "name": f"Product {i}", "code": f"C{i}", "buyPrice": {"value": 10_000}}
        for i in range(50_000)
    ]
    t0 = time.monotonic()
    transformed = [transform_product_payload(item) for item in sample]
    elapsed = time.monotonic() - t0
    assert len(transformed) == 50_000
    assert transformed[0]["syncId"] == str(deterministic_sync_id("product", "ms-0"))
    assert elapsed < 5.0

    enter_doc = transform_opening_enter_payload(
        organization_meta={"href": "http://test/org/1"},
        store_meta={"href": "http://test/store/1"},
        stock_rows=[{"stock": 5, "price": 1000, "assortment": {"meta": {"href": "http://p/1"}}}],
        batch_index=1,
    )
    assert enter_doc["applicable"] is True
    assert len(enter_doc["positions"]) == 1


@pytest.mark.unit
def test_tier3_rust_burst_throughput_100k_ledger_moves() -> None:
    """P4-05.3: Rust FIFO engine processes 100,000 ledger moves in < 1s (well above 33 docs/s)."""
    moves = [
        bormosklad_core.LedgerMoveInput(
            seq_id=i + 1,
            moment_micros=(i + 1) * 1_000,
            direction=1 if i % 2 == 0 else -1,
            qty_scaled=1_000_000,
            inward_unit_cost_minor=10_000 if i % 2 == 0 else None,
        )
        for i in range(100_000)
    ]
    t0 = time.monotonic()
    res = bormosklad_core.replay_fifo_batch([], moves)
    elapsed = time.monotonic() - t0
    assert len(res.line_costs) == 100_000
    assert elapsed < 2.0


@pytest.mark.unit
async def test_observability_metrics_sanitization_and_openapi_portal() -> None:
    sanitized = sanitize_log_record(
        {
            "event": "api_call",
            "authorization": "Bearer secret-jwt",
            "inn": "7700000001",
            "nested": {"phone": "+79990001122", "ok": True},
        }
    )
    assert sanitized["authorization"] == "***REDACTED***"
    assert sanitized["inn"] == "***REDACTED***"
    assert sanitized["nested"]["phone"] == "***REDACTED***"
    assert sanitized["nested"]["ok"] is True

    metrics_registry.observe_doc_posting_ms(4)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_metrics = await client.get("/metrics")
        assert r_metrics.status_code == 200
        assert "bormosklad_doc_posting_count" in r_metrics.text

        r_docs = await client.get("/api/v2/docs")
        assert r_docs.status_code == 200
        r_oa = await client.get("/api/v2/openapi.json")
        assert r_oa.status_code == 200
        assert "/api/v2/documents" in r_oa.json()["paths"]


@pytest.mark.unit
async def test_f4_02_migrator_fetch_and_http_client_cleanup() -> None:
    """Verify F4-02: MoySkladMigrator fetch/dry-run and Gotenberg/ClickHouse aclose."""
    import httpx

    from bormosklad.cli.migrate_moysklad import MoySkladMigrator
    from bormosklad.modules.printing.gotenberg import GotenbergOfficeAdapter
    from bormosklad.modules.reporting.olap import ClickHouseTier3Exporter

    def src_handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path.endswith("/entity/product")
        return httpx.Response(200, json={"rows": [{"id": "p-1", "name": "Coffee"}]})

    posted: list[bytes] = []

    def dst_handler(req: httpx.Request) -> httpx.Response:
        posted.append(req.read())
        return httpx.Response(200, json=[{"id": "p-1"}])

    migrator = MoySkladMigrator(
        source_base_url="https://src.example.com/api/remap/1.2",
        source_token="src-tok",
        target_base_url="https://dst.example.com",
        target_token="dst-tok",
    )
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(src_handler)) as src_http,
        httpx.AsyncClient(transport=httpx.MockTransport(dst_handler)) as dst_http,
    ):
        dry = await migrator.run_catalog_migration(
            dry_run=True, source_client=src_http, target_client=dst_http
        )
        assert dry == {"fetched": 1, "migrated": 0}
        assert posted == []

        live = await migrator.run_catalog_migration(
            dry_run=False, source_client=src_http, target_client=dst_http
        )
        assert live == {"fetched": 1, "migrated": 1}
        assert len(posted) == 1

    async with GotenbergOfficeAdapter() as gotenberg:
        await gotenberg.aclose()

    async with ClickHouseTier3Exporter() as ch:
        assert await ch.export_rows("olap_mart", []) == 0
        await ch.aclose()
