"""Shared pytest fixtures for BormoSklad unit and PostgreSQL 18 integration tests."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from psycopg.conninfo import make_conninfo

from bormosklad.core.config import reset_settings_cache
from bormosklad.core.db import create_db_pool


@pytest.fixture(autouse=True)
def _auto_reset_settings_cache() -> None:
    reset_settings_cache()


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

APP_DATABASE_URL = os.environ.get("DATABASE_URL") or make_conninfo(
    host=os.environ.get("PGHOST", "localhost"),
    port=int(os.environ.get("PGPORT", "5432")),
    dbname=os.environ.get("PGDATABASE", "bormosklad"),
    user="bormosklad_app",
    password=os.environ.get("BORMOSKLAD_DB_PASSWORD", ""),
)
ADMIN_DATABASE_URL = os.environ.get("TEST_ADMIN_DATABASE_URL") or make_conninfo(
    host=os.environ.get("PGHOST", "localhost"),
    port=int(os.environ.get("PGPORT", "5432")),
    dbname=os.environ.get("PGDATABASE", "bormosklad"),
    user=os.environ.get("PGUSER", "postgres"),
    password=os.environ.get("PGPASSWORD", ""),
)


@pytest.fixture
async def app_pool() -> AsyncGenerator[AsyncConnectionPool[AsyncConnection]]:
    """Async connection pool using the non-superuser `bormosklad_app` role (FORCE RLS active)."""
    pool = create_db_pool(APP_DATABASE_URL, min_size=1, max_size=4)
    async with pool:
        yield pool


@pytest.fixture
async def admin_pool() -> AsyncGenerator[AsyncConnectionPool[AsyncConnection]]:
    """Async connection pool using superuser role ONLY for test tenant setup and cleanup."""
    pool = create_db_pool(ADMIN_DATABASE_URL, min_size=1, max_size=2)
    async with pool:
        yield pool
