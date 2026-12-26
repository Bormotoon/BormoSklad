"""Procrastinate transactional task queue application (PostgreSQL-backed, no Redis)."""

from __future__ import annotations

import asyncio
import atexit
import contextlib

import procrastinate

from bormosklad.core.config import get_settings
from bormosklad.core.observability import configure_logging

_shutdown_tasks: set[asyncio.Task[None]] = set()


def _shutdown_worker_pool() -> None:
    from bormosklad.workers.tasks import close_worker_pool

    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(close_worker_pool())
        _shutdown_tasks.add(task)
        task.add_done_callback(_shutdown_tasks.discard)
    except RuntimeError:
        with contextlib.suppress(Exception, asyncio.CancelledError):
            asyncio.run(close_worker_pool())


def create_worker_app() -> procrastinate.App:
    settings = get_settings()
    configure_logging(env=settings.env, log_level=settings.log_level)
    atexit.register(_shutdown_worker_pool)
    return procrastinate.App(
        connector=procrastinate.PsycopgConnector(conninfo=settings.database_url),
        import_paths=["bormosklad.workers.tasks"],
    )


worker_app = create_worker_app()
