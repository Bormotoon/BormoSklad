from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
import pytest

from bormosklad.api.app import create_app

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.unit
async def test_health_endpoint() -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    payload: dict[str, str] = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "bormosklad"


@pytest.mark.unit
async def test_spa_fallback_and_api_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "index.html").write_text(
        "<html><body>BormoSklad SPA</body></html>", encoding="utf-8"
    )
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "app.js").write_text("console.log('ok');", encoding="utf-8")
    monkeypatch.setenv("BORMOSKLAD_STATIC_DIR", str(tmp_path))

    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        root_resp = await client.get("/")
        assert root_resp.status_code == 200
        assert "BormoSklad SPA" in root_resp.text

        route_resp = await client.get("/catalog")
        assert route_resp.status_code == 200
        assert "BormoSklad SPA" in route_resp.text

        asset_resp = await client.get("/assets/app.js")
        assert asset_resp.status_code == 200
        assert "console.log" in asset_resp.text

        api_404 = await client.get("/api/v2/nonexistent")
        assert api_404.status_code == 404
        assert api_404.json() == {"detail": "Not Found"}

        traversal = await client.get("/../../etc/passwd")
        assert traversal.status_code == 200
        assert "root:" not in traversal.text
        assert "BormoSklad SPA" in traversal.text
