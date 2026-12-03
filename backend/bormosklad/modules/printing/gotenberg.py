"""Optional Gotenberg adapter for .xlsx/.docx customtemplate Office-to-PDF rendering."""

from __future__ import annotations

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

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=30.0)
        return self._client

    async def convert_office_to_pdf(self, filename: str, content: bytes) -> bytes:
        client = self._get_client()
        resp = await client.post(
            f"{self.base_url}/forms/libreoffice/convert",
            files={"files": (filename, content)},
        )
        resp.raise_for_status()
        return resp.content
