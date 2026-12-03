"""Optional Gotenberg adapter for .xlsx/.docx customtemplate Office-to-PDF rendering."""

from __future__ import annotations

import httpx


class GotenbergOfficeAdapter:
    """Renders .xlsx / .docx customtemplate files via Gotenberg (`profiles: ['office-print']`)."""

    def __init__(self, base_url: str = "http://gotenberg:3000") -> None:
        self.base_url = base_url.rstrip("/")

    async def convert_office_to_pdf(self, filename: str, content: bytes) -> bytes:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{self.base_url}/forms/libreoffice/convert",
                files={"files": (filename, content)},
            )
            resp.raise_for_status()
            return resp.content
