"""FastAPI application factory for BormoSklad (Granian ASGI entrypoint)."""

from __future__ import annotations

import asyncio
import hmac
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import bormosklad_core
import httpx
import orjson
from fastapi import FastAPI, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from bormosklad import __version__
from bormosklad.api.mcp_router import mcp_router
from bormosklad.api.pos10.router import pos10_router
from bormosklad.api.remap12.router import (
    RateLimitExceededError,
    StrictGzipRequiredError,
    remap12_router,
    remap_error_response,
)
from bormosklad.api.v2.deps import AuthDep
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
from bormosklad.core.events import event_broadcaster, run_pg_listen_loop
from bormosklad.core.observability import configure_logging, metrics_registry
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
        prepare_threshold=settings.db_prepare_threshold,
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
        stop_event = asyncio.Event()
        listen_task = asyncio.create_task(
            run_pg_listen_loop(settings.database_url, event_broadcaster, stop_event)
        )
        try:
            yield
        finally:
            stop_event.set()
            listen_task.cancel()
            with __import__("contextlib").suppress(asyncio.CancelledError):
                await listen_task


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(env=settings.env, log_level=settings.log_level)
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

    @app.middleware("http")
    async def request_id_and_metrics_middleware(request: Request, call_next: Any) -> Response:
        import structlog

        from bormosklad.core.uuid7 import uuid7

        raw_rid = request.headers.get("X-Request-Id", "").strip()
        req_id = raw_rid if (raw_rid and len(raw_rid) <= 128) else str(uuid7())
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=req_id)
        t0 = time.monotonic_ns()
        response: Response = await call_next(request)
        elapsed_ms = max(0, (time.monotonic_ns() - t0) // 1_000_000)
        route_obj = request.scope.get("route")
        route_tpl = getattr(route_obj, "path", request.url.path) if route_obj else "unmatched"
        metrics_registry.observe_http_request(
            request.method, str(route_tpl), response.status_code, elapsed_ms
        )
        response.headers["X-Request-Id"] = req_id
        return response

    class _SelectiveGZipMiddleware:
        """Apply GZip compression to normal responses while bypassing SSE streams."""

        def __init__(self, asgi_app: Any, minimum_size: int = 500) -> None:
            self._inner = asgi_app
            self._gzip = GZipMiddleware(asgi_app, minimum_size=minimum_size)

        async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
            if scope.get("type") == "http" and scope.get("path") == "/api/v2/events/stream":
                await self._inner(scope, receive, send)
                return
            await self._gzip(scope, receive, send)

    app.add_middleware(_SelectiveGZipMiddleware, minimum_size=500)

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

        pool_ref = getattr(request.app.state, "db_pool", None)
        p_size = p_avail = p_wait = 0
        if pool_ref is not None and hasattr(pool_ref, "get_stats"):
            p_stats = pool_ref.get_stats()
            p_size = int(p_stats.get("pool_size", 0))
            p_avail = int(p_stats.get("pool_available", 0))
            p_wait = int(p_stats.get("requests_waiting", 0))
        return PlainTextResponse(
            metrics_registry.render_prometheus(
                procrastinate_depth=depth_val,
                sync_lag_count=lag_val,
                db_pool_size=p_size,
                db_pool_available=p_avail,
                db_pool_waiting=p_wait,
            ),
            media_type="text/plain; version=0.0.4",
        )

    app.include_router(api_v2_router)
    app.include_router(remap12_router)
    app.include_router(pos10_router)
    app.include_router(vendor10_router)
    app.include_router(mcp_router)

    @app.post("/api/v2/events/ticket", tags=["events"])
    async def create_sse_ticket(auth: AuthDep) -> dict[str, str]:
        """Issue a short-lived single-use SSE ticket bound to the caller's tenant."""
        return {"ticket": event_broadcaster.issue_ticket(auth.tenant_id, ttl_seconds=60)}

    @app.get("/api/v2/events/stream", tags=["events"])
    async def sse_events_stream(
        request: Request,
        max_events: int | None = Query(default=None, ge=1, le=100),
        ticket: str | None = Query(default=None),
    ) -> StreamingResponse:
        from uuid import UUID

        from bormosklad.api.auth import is_token_revoked, verify_scoped_token
        from bormosklad.core.errors import AuthenticationError

        pool = request.app.state.db_pool

        auth_hdr = request.headers.get("Authorization", "")
        if ticket:
            tid_str = await event_broadcaster.consume_ticket_db(pool, ticket)
            if tid_str is None:
                raise AuthenticationError("Invalid or expired SSE ticket")
            tenant_id = UUID(tid_str)
        elif auth_hdr.startswith("Bearer "):
            ctx = verify_scoped_token(auth_hdr.removeprefix("Bearer ").strip())
            if await is_token_revoked(pool, ctx.tenant_id, ctx.token_id):
                raise AuthenticationError("Token was revoked")
            tenant_id = ctx.tenant_id
        else:
            raise AuthenticationError("Missing Bearer token or SSE ticket")

        async def _event_gen() -> AsyncGenerator[bytes]:
            sub_q = event_broadcaster.subscribe(tenant_id)
            try:
                # Initial snapshot once on connect (no polling loop!)
                async with tenant_tx(pool, tenant_id) as conn:
                    cur1 = await conn.execute(
                        """
                        SELECT status, COUNT(*)::int
                        FROM async_tasks
                        WHERE tenant_id = %s
                        GROUP BY status
                        """,
                        (tenant_id,),
                    )
                    task_counts = {str(r[0]): int(r[1]) for r in await cur1.fetchall()}
                    cur2 = await conn.execute(
                        """
                        SELECT COUNT(*)::int
                        FROM stock_sync_state
                        WHERE tenant_id = %s AND dirty = TRUE
                        """,
                        (tenant_id,),
                    )
                    dirty_row = await cur2.fetchone()
                    dirty_count = int(dirty_row[0]) if dirty_row else 0
                init_payload = orjson.dumps(
                    {
                        "tenant_id": str(tenant_id),
                        "async_tasks": task_counts,
                        "dirty_sync_count": dirty_count,
                    }
                ).decode("utf-8")
                yield f"event: status\ndata: {init_payload}\n\n".encode()
                emitted = 1
                while max_events is None or emitted < max_events:
                    if await request.is_disconnected():
                        break
                    try:
                        evt = await asyncio.wait_for(sub_q.get(), timeout=15.0)
                        evt_bytes = orjson.dumps(evt).decode("utf-8")
                        yield f"event: update\ndata: {evt_bytes}\n\n".encode()
                        emitted += 1
                    except TimeoutError:
                        yield b": ping\n\n"
            finally:
                event_broadcaster.unsubscribe(tenant_id, sub_q)

        return StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Content-Encoding": "identity",
            },
        )

    static_root = Path(settings.static_dir).resolve()
    index_file = static_root / "index.html"
    if static_root.is_dir() and index_file.is_file():
        assets_dir = static_root / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="static-assets")

        _reserved_prefixes = ("api/", "health", "metrics", "mcp", "docs", "redoc", "openapi.json")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str) -> Any:
            normalized = full_path.lstrip("/")
            if normalized == "api" or normalized.startswith(_reserved_prefixes):
                return JSONResponse({"detail": "Not Found"}, status_code=status.HTTP_404_NOT_FOUND)
            if normalized:
                candidate = (static_root / normalized).resolve()
                if candidate.is_relative_to(static_root) and candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(index_file)

    return app


app = create_app()
