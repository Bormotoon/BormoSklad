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
