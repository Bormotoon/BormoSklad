from __future__ import annotations

import httpx
import pytest

from bormosklad.api.app import create_app


@pytest.mark.unit
async def test_health_endpoint() -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    payload: dict[str, str] = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "bormosklad"
