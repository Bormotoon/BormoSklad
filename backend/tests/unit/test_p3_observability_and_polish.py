"""Unit tests for PHASE P3 (P3-01, P3-02): Observability, Healthchecks, CORS, Polish."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from bormosklad.api.app import create_app
from bormosklad.core.money import MinorMoney
from bormosklad.core.observability import sanitize_log_record
from bormosklad.modules.mrp.service import allocate_processing_output_costs
from bormosklad.modules.printing.gotenberg import GotenbergOfficeAdapter


@pytest.mark.unit
def test_p3_01_sanitize_log_record_recursive_lists_and_tuples() -> None:
    raw = {
        "user": "alice",
        "headers": [{"authorization": "Bearer secret"}, ("password", {"token": "abc"})],
        "nested": ({"email": "a@b.c", "safe": 42},),
    }
    clean = sanitize_log_record(raw)
    assert clean["user"] == "alice"
    assert clean["headers"][0]["authorization"] == "***REDACTED***"
    assert clean["headers"][1][1]["token"] == "***REDACTED***"
    assert isinstance(clean["nested"], tuple)
    assert clean["nested"][0]["email"] == "***REDACTED***"
    assert clean["nested"][0]["safe"] == 42


@pytest.mark.unit
async def test_p3_01_healthchecks_metrics_and_cors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BORMOSKLAD_CORS_ORIGINS", '["https://app.bormosklad.local"]')
    app = create_app()
    app.state.db_pool = None

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_live = await client.get("/health/live")
        assert r_live.status_code == 200
        assert r_live.json()["status"] == "ok"

        r_ready = await client.get("/health/ready")
        assert r_ready.status_code == 503

        r_metrics = await client.get("/metrics")
        assert r_metrics.status_code == 200
        assert "bormosklad_http_429_total" in r_metrics.text
        assert "bormosklad_procrastinate_queue_depth" in r_metrics.text
        assert "bormosklad_stock_sync_lag_count" in r_metrics.text

        r_cors = await client.options(
            "/health/live",
            headers={
                "Origin": "https://app.bormosklad.local",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert r_cors.headers.get("access-control-allow-origin") == "https://app.bormosklad.local"


@pytest.mark.unit
async def test_p3_02_mrp_weight_validation_and_gotenberg_client_reuse() -> None:
    with pytest.raises(ValueError, match="weight_coeffs length"):
        allocate_processing_output_costs(
            MinorMoney(100_0000),
            MinorMoney(0),
            [Decimal("1"), Decimal("2")],
            [100],
            mode="weighted",
        )

    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"%PDF-1.4")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as shared:
        adapter = GotenbergOfficeAdapter(client=shared)
        pdf1 = await adapter.convert_office_to_pdf("a.xlsx", b"1")
        pdf2 = await adapter.convert_office_to_pdf("b.xlsx", b"2")
        assert pdf1 == b"%PDF-1.4"
        assert pdf2 == b"%PDF-1.4"
        assert calls == 2


@pytest.mark.unit
def test_f3_05_remap_filter_range_vendor_status_and_commerceml() -> None:
    """Verify F3-05: attribute URL filter, \\; escape, +03:00 range, VendorStatus, CommerceML."""
    from datetime import UTC, datetime

    import bormosklad_core
    from pydantic import ValidationError

    from bormosklad.api.remap12.reports import parse_range
    from bormosklad.api.remap12.serializers import mask_cost_fields
    from bormosklad.api.vendor10 import VendorStatusUpdate
    from bormosklad.modules.integrations.commerceml.exchange import (
        decode_xml_input,
        export_commerceml_catalog,
    )

    attr_url = (
        "https://api.moysklad.ru/api/remap/1.2/entity/product/metadata/attributes/"
        "01900000-0000-7000-8000-000000000001"
    )
    clauses = bormosklad_core.parse_remap_filter(rf"name=a\;b;{attr_url}=vip")
    assert len(clauses) == 2
    assert clauses[0].value == "a;b"
    assert clauses[1].field == "attr.01900000-0000-7000-8000-000000000001"

    dt_from, dt_to = parse_range(
        "2026-12-03T12:00:00+03:00",
        "2026-12-03T15:00:00",
        tz_name="Europe/Moscow",
    )
    assert dt_from == datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
    assert dt_to == datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

    masked = mask_cost_fields({"sellCost": 100, "profit": 50, "name": "ok"}, can_view_cost=False)
    assert masked == {"name": "ok"}

    assert VendorStatusUpdate(status="Activated").status == "Activated"
    with pytest.raises(ValidationError):
        VendorStatusUpdate(status="INVALID_STATE")  # type: ignore[arg-type]

    xml_bytes = (
        '<?xml version="1.0" encoding="windows-1251"?>'
        "<Root><Text>windows-1251 literal</Text></Root>"
    ).encode("windows-1251")
    decoded = decode_xml_input(xml_bytes)
    assert 'encoding="utf-8"' in decoded
    assert "windows-1251 literal" in decoded

    imp, _ = export_commerceml_catalog(
        [{"id": "1", "name": "X", "barcodes": [{"gtin": "4600000000999"}]}]
    )
    assert "4600000000999" in imp


@pytest.mark.unit
async def test_f8_request_id_structlog_masking_metrics_types_and_multiprocess(
    tmp_path: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from pathlib import Path

    import structlog
    from structlog.testing import capture_logs

    from bormosklad.core.observability import MetricsRegistry, configure_logging

    # 1. X-Request-Id header returned by API
    app = create_app()
    app.state.db_pool = None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/health/live", headers={"X-Request-Id": "req-f8-test-123"})
        assert r.status_code == 200
        assert r.headers.get("x-request-id") == "req-f8-test-123"
        r_m = await client.get("/metrics")
        assert r_m.status_code == 200
        assert "# TYPE bormosklad_http_requests_total counter" in r_m.text
        assert "# TYPE bormosklad_http_request_duration_ms histogram" in r_m.text
        assert 'bormosklad_http_request_duration_ms_bucket{le="+Inf"}' in r_m.text
        assert "bormosklad_http_request_duration_ms_sum" in r_m.text
        assert "bormosklad_http_request_duration_ms_count" in r_m.text

    # 2. structlog sanitization masks passwords & tokens
    configure_logging(env="production", log_level="INFO")
    with capture_logs() as cap:
        log = structlog.get_logger("f8-test")
        log.info("login", password="SuperSecretPassword!", token="tok-123", user="bob")
    # sanitize_log_record runs in configured processor chain; also assert directly
    assert len(cap) == 1
    from bormosklad.core.observability import sanitize_log_record

    redacted = sanitize_log_record(dict(cap[0]))
    assert redacted["password"] == "***REDACTED***"
    assert redacted["token"] == "***REDACTED***"
    assert redacted["user"] == "bob"

    # 3. Multiprocess merge across 2 PID snapshot files + label escaping
    assert isinstance(tmp_path, Path)
    mp_dir = tmp_path / "prom_mp"
    mp_dir.mkdir()
    (mp_dir / "metrics_101.json").write_text(
        json.dumps(
            {
                "http_429_total": 3,
                "doc_posting_count": 2,
                "doc_posting_sum_ms": 50,
                "http_requests_total": {'GET\t/a"b\n\t2xx': 4},
                "worker_tasks_total": {"costing.repost_sku\tok": 7},
            }
        ),
        encoding="utf-8",
    )
    (mp_dir / "metrics_102.json").write_text(
        json.dumps(
            {
                "http_429_total": 5,
                "doc_posting_count": 3,
                "doc_posting_sum_ms": 75,
                "http_requests_total": {'GET\t/a"b\n\t2xx': 6},
                "worker_tasks_total": {"costing.repost_sku\tok": 2},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(mp_dir))
    reg = MetricsRegistry()
    rendered = reg.render_prometheus()
    assert "bormosklad_http_429_total 8" in rendered
    assert "bormosklad_doc_posting_count 5" in rendered
    assert "bormosklad_doc_posting_sum_ms 125" in rendered
    assert (
        'bormosklad_http_requests_total{method="GET",route="/a\\"b\\n",status="2xx"} 10' in rendered
    )
    assert "# TYPE bormosklad_worker_tasks_total counter" in rendered
    assert 'bormosklad_worker_tasks_total{task="costing.repost_sku",status="ok"} 9' in rendered
