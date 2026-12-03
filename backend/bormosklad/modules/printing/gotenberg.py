"""Optional Gotenberg adapter for .xlsx/.docx customtemplate Office-to-PDF rendering."""

from __future__ import annotations

from typing import Self

import httpx


class GotenbergOfficeAdapter:
    """Renders .xlsx / .docx customtemplate files via Gotenberg (`profiles: ['office-print']`)."""

    def __init__(
        self,
        base_url: str = "http://gotenberg:3000",
        *,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = client
        self._owns_client = client is None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=30.0)
            self._owns_client = True
        return self._client

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        await self.aclose()

    async def convert_office_to_pdf(self, filename: str, content: bytes) -> bytes:
        client = self._get_client()
        resp = await client.post(
            f"{self.base_url}/forms/libreoffice/convert",
            files={"files": (filename, content)},
        )
        resp.raise_for_status()
        return resp.content
