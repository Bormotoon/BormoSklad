"""FastAPI application factory for BormoSklad (Granian ASGI entrypoint)."""

from __future__ import annotations

import asyncio
import hmac
import logging
import time
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import httpx
import bormosklad_core
import orjson
from fastapi import FastAPI, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

from bormosklad import __version__
from bormosklad.api.mcp_router import mcp_router
from bormosklad.api.pos10.router import pos10_router
from bormosklad.api.remap12.router import (
    RateLimitExceededError,
    StrictGzipRequiredError,
    remap12_router,
    remap_error_response,
)
from bormosklad.api.v2.deps import AuthDep, DbPoolDep
from bormosklad.api.v2.router import api_v2_router
from bormosklad.api.vendor10 import vendor10_router
from bormosklad.core.config import get_settings
from bormosklad.core.db import create_db_pool, tenant_tx
from bormosklad.core.errors import (
    BormoSkladError,
    ClosedPeriodError,
    InsufficientStockError,
    PermissionDeniedError,
)
from bormosklad.core.observability import metrics_registry
from bormosklad.modules.retail.marking import GIS_MT_TIMEOUT_SEC, HttpGisMtClient

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings = get_settings()
    pool = create_db_pool(
        settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
    )
    async with (
        pool,
        httpx.AsyncClient(timeout=GIS_MT_TIMEOUT_SEC) as gis_mt_http,
    ):
        app.state.db_pool = pool
        if settings.gis_mt_token or settings.gis_mt_api_key:
            app.state.gis_mt_client = HttpGisMtClient(
                base_url=settings.gis_mt_base_url,
                token=settings.gis_mt_token,
                api_key=settings.gis_mt_api_key,
                client=gis_mt_http,
            )
        else:
            app.state.gis_mt_client = None
        yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="BormoSklad API",
        version=__version__,
        openapi_url="/api/v2/openapi.json",
        docs_url="/api/v2/docs",
        default_response_class=JSONResponse,
        lifespan=lifespan,
    )

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    app.add_middleware(GZipMiddleware, minimum_size=500)

    @app.exception_handler(StrictGzipRequiredError)
    async def strict_gzip_handler(_request: Request, _exc: StrictGzipRequiredError) -> Response:
        return Response(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE)

    @app.exception_handler(RateLimitExceededError)
    async def rate_limit_handler(_request: Request, exc: RateLimitExceededError) -> JSONResponse:
        metrics_registry.inc_429()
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
        logger.warning("Validation ValueError on %s: %s", request.url.path, exc)
        if request.url.path.startswith("/api/remap/1.2/"):
            return remap_error_response(
                status.HTTP_400_BAD_REQUEST, "Invalid request value", code=1005
            )
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": "Invalid request value", "code": 1005},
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
        request: Request, exc: InsufficientStockError
    ) -> JSONResponse:
        if request.url.path.startswith("/api/remap/1.2/"):
            return remap_error_response(status.HTTP_409_CONFLICT, exc.message, code=exc.code)
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={"detail": exc.message, "code": exc.code},
        )

    @app.exception_handler(ClosedPeriodError)
    async def closed_period_handler(request: Request, exc: ClosedPeriodError) -> JSONResponse:
        if request.url.path.startswith("/api/remap/1.2/"):
            return remap_error_response(status.HTTP_409_CONFLICT, exc.message, code=exc.code)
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
    @app.get("/health/live", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "bormosklad", "version": __version__}

    @app.get("/health/ready", tags=["system"])
    async def health_ready(request: Request) -> JSONResponse:
        pool = getattr(request.app.state, "db_pool", None)
        if pool is None:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "unavailable", "detail": "db_pool not initialized"},
            )
        try:
            async with pool.connection() as conn:
                await conn.execute("SELECT 1")
            return JSONResponse(
                status_code=status.HTTP_200_OK,
                content={"status": "ready", "service": "bormosklad", "version": __version__},
            )
        except Exception:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "unavailable"},
            )

    metrics_cache: dict[str, float | int] = {"ts": 0.0, "depth": 0, "lag": 0}
    metrics_lock = asyncio.Lock()

    @app.get("/metrics", tags=["system"])
    async def prometheus_metrics(request: Request) -> PlainTextResponse:
        settings = get_settings()
        if settings.env not in ("development", "test") or settings.metrics_token:
            expected = settings.metrics_token or settings.admin_api_key
            auth_hdr = request.headers.get("authorization", "")
            admin_hdr = request.headers.get("x-admin-key", "")
            bearer_tok = (
                auth_hdr.removeprefix("Bearer ").strip() if auth_hdr.startswith("Bearer ") else ""
            )
            if not (
                (bearer_tok and hmac.compare_digest(bearer_tok, expected))
                or (admin_hdr and hmac.compare_digest(admin_hdr, settings.admin_api_key))
            ):
                return PlainTextResponse("Unauthorized", status_code=status.HTTP_401_UNAUTHORIZED)

        now = time.monotonic()
        async with metrics_lock:
            if now - float(metrics_cache["ts"]) >= 5.0:
                pool = getattr(request.app.state, "db_pool", None)
                depth = 0
                lag = 0
                if pool is not None:
                    try:
                        async with pool.connection() as conn:
                            cur = await conn.execute(
                                "SELECT procrastinate_depth, sync_lag_count "
                                "FROM public.get_system_metrics_snapshot()"
                            )
                            snap = await cur.fetchone()
                            if snap is not None:
                                depth = int(snap[0])
                                lag = int(snap[1])
                    except Exception:
                        depth = 0
                        lag = 0
                metrics_cache["ts"] = now
                metrics_cache["depth"] = depth
                metrics_cache["lag"] = lag
            depth_val = int(metrics_cache["depth"])
            lag_val = int(metrics_cache["lag"])

        return PlainTextResponse(
            metrics_registry.render_prometheus(
                procrastinate_depth=depth_val,
                sync_lag_count=lag_val,
            ),
            media_type="text/plain; version=0.0.4",
        )

    app.include_router(api_v2_router)
    app.include_router(remap12_router)
    app.include_router(pos10_router)
    app.include_router(vendor10_router)
    app.include_router(mcp_router)

    @app.get("/api/v2/events/stream", tags=["events"])
    async def sse_events_stream(
        request: Request,
        pool: DbPoolDep,
        auth: AuthDep,
        max_events: int | None = Query(default=None, ge=1, le=100),
    ) -> StreamingResponse:
        async def _event_gen() -> AsyncGenerator[bytes]:
            emitted = 0
            while max_events is None or emitted < max_events:
                if await request.is_disconnected():
                    break
                async with tenant_tx(pool, auth.tenant_id) as conn:
                    cur1 = await conn.execute(
                        """
                        SELECT status, COUNT(*)::int
                        FROM async_tasks
                        WHERE tenant_id = %s
                        GROUP BY status
                        """,
                        (auth.tenant_id,),
                    )
                    task_counts = {str(r[0]): int(r[1]) for r in await cur1.fetchall()}
                    cur2 = await conn.execute(
                        """
                        SELECT COUNT(*)::int
                        FROM stock_sync_state
                        WHERE tenant_id = %s AND dirty = TRUE
                        """,
                        (auth.tenant_id,),
                    )
                    dirty_row = await cur2.fetchone()
                    dirty_count = int(dirty_row[0]) if dirty_row else 0
                payload = orjson.dumps(
                    {
                        "tenant_id": str(auth.tenant_id),
                        "async_tasks": task_counts,
                        "dirty_sync_count": dirty_count,
                    }
                ).decode("utf-8")
                yield f"event: status\ndata: {payload}\n\n".encode()
                emitted += 1
                if max_events is not None and emitted >= max_events:
                    break
                await asyncio.sleep(2.0)

        return StreamingResponse(_event_gen(), media_type="text/event-stream")

    return app


app = create_app()
