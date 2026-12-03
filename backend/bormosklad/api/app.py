"""FastAPI application factory for BormoSklad (Granian ASGI entrypoint)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import bormosklad_core
import orjson
from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from bormosklad import __version__
from bormosklad.api.mcp_router import mcp_router
from bormosklad.api.pos10.router import pos10_router
from bormosklad.api.remap12.router import (
    RateLimitExceededError,
    StrictGzipRequiredError,
    remap12_router,
    remap_error_response,
)
from bormosklad.api.v2.router import api_v2_router
from bormosklad.api.vendor10 import vendor10_router
from bormosklad.core.config import get_settings
from bormosklad.core.db import create_db_pool
from bormosklad.core.errors import (
    BormoSkladError,
    ClosedPeriodError,
    InsufficientStockError,
    PermissionDeniedError,
)
from bormosklad.core.observability import metrics_registry

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings = get_settings()
    pool = create_db_pool(
        settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
    )
    async with pool:
        app.state.db_pool = pool
        yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="BormoSklad API",
        version=__version__,
        openapi_url="/api/v2/openapi.json",
        docs_url="/api/v2/docs",
        default_response_class=JSONResponse,
        lifespan=lifespan,
    )

    app.add_middleware(GZipMiddleware, minimum_size=500)

    @app.exception_handler(StrictGzipRequiredError)
    async def strict_gzip_handler(_request: Request, _exc: StrictGzipRequiredError) -> Response:
        return Response(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE)

    @app.exception_handler(RateLimitExceededError)
    async def rate_limit_handler(_request: Request, exc: RateLimitExceededError) -> JSONResponse:
        return remap_error_response(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Превышен лимит запросов",
            code=1073,
            headers=exc.headers,
        )

    @app.exception_handler(PermissionDeniedError)
    async def permission_denied_handler(
        request: Request, exc: PermissionDeniedError
    ) -> JSONResponse:
        if request.url.path.startswith("/api/remap/1.2/"):
            err_code = 1056 if exc.status_code == status.HTTP_401_UNAUTHORIZED else exc.code
            return remap_error_response(exc.status_code, exc.message, code=err_code)
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "code": exc.code},
        )

    @app.exception_handler(bormosklad_core.RemapFilterSyntaxError)
    async def remap_filter_syntax_handler(
        request: Request, exc: bormosklad_core.RemapFilterSyntaxError
    ) -> JSONResponse:
        if request.url.path.startswith("/api/remap/1.2/"):
            return remap_error_response(
                status.HTTP_400_BAD_REQUEST,
                str(exc),
                code=1020,
                parameter="filter",
            )
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": str(exc), "code": 1020},
        )

    @app.exception_handler(ValueError)
    async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
        if request.url.path.startswith("/api/remap/1.2/"):
            return remap_error_response(status.HTTP_400_BAD_REQUEST, str(exc), code=1005)
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": str(exc), "code": 1005},
        )

    @app.exception_handler(orjson.JSONDecodeError)
    async def json_decode_error_handler(
        request: Request, _exc: orjson.JSONDecodeError
    ) -> JSONResponse:
        if request.url.path.startswith("/api/remap/1.2/"):
            return remap_error_response(
                status.HTTP_400_BAD_REQUEST, "Malformed JSON payload", code=1006
            )
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": "Malformed JSON payload", "code": 1006},
        )

    @app.exception_handler(InsufficientStockError)
    async def insufficient_stock_handler(
        _request: Request, exc: InsufficientStockError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": exc.message, "code": exc.code},
        )

    @app.exception_handler(ClosedPeriodError)
    async def closed_period_handler(_request: Request, exc: ClosedPeriodError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": exc.message, "code": exc.code},
        )

    @app.exception_handler(BormoSkladError)
    async def domain_error_handler(request: Request, exc: BormoSkladError) -> JSONResponse:
        if request.url.path.startswith("/api/remap/1.2/"):
            return remap_error_response(status.HTTP_400_BAD_REQUEST, exc.message, code=exc.code)
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": exc.message, "code": exc.code},
        )

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "bormosklad", "version": __version__}

    @app.get("/metrics", tags=["system"])
    async def prometheus_metrics() -> PlainTextResponse:
        return PlainTextResponse(
            metrics_registry.render_prometheus(),
            media_type="text/plain; version=0.0.4",
        )

    app.include_router(api_v2_router)
    app.include_router(remap12_router)
    app.include_router(pos10_router)
    app.include_router(vendor10_router)
    app.include_router(mcp_router)
    return app


app = create_app()
