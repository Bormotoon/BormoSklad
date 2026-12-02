"""FastAPI application factory for BormoSklad (Granian ASGI entrypoint)."""

from __future__ import annotations

from fastapi import FastAPI

from bormosklad import __version__


def create_app() -> FastAPI:
    app = FastAPI(
        title="BormoSklad API",
        version=__version__,
        openapi_url="/api/v2/openapi.json",
        docs_url="/api/v2/docs",
    )

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "bormosklad", "version": __version__}

    return app


app = create_app()
