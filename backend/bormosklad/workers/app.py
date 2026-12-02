"""Procrastinate transactional task queue application (PostgreSQL-backed, no Redis)."""

from __future__ import annotations

import procrastinate

from bormosklad.core.config import get_settings


def create_worker_app() -> procrastinate.App:
    settings = get_settings()
    return procrastinate.App(
        connector=procrastinate.PsycopgConnector(conninfo=settings.database_url),
        import_paths=["bormosklad.workers.tasks"],
    )


worker_app = create_worker_app()
