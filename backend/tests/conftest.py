"""Shared pytest fixtures for BormoSklad unit and PostgreSQL 18 integration tests."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from bormosklad.core.db import create_db_pool

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from psycopg import AsyncConnection
    from psycopg_pool import AsyncConnectionPool

APP_DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql://bormosklad_app@localhost:5432/bormosklad",
)
ADMIN_DATABASE_URL = os.environ.get(
    "TEST_ADMIN_DATABASE_URL",
    "postgresql://postgres@localhost:5432/bormosklad",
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
