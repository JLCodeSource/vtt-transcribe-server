"""Scratch databases for the start-up migration tests: SQLite always, PostgreSQL when one is available.

Set ``VTT_TEST_POSTGRES_URL`` to an empty scratch database (``postgresql+asyncpg://user:password@host/db``) to run the
PostgreSQL variants too; their tables are created and dropped again.
"""

import asyncio
import os
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool, StaticPool

from vtt_server import database
from vtt_server.models import User

POSTGRES_URL = os.getenv("VTT_TEST_POSTGRES_URL")
BACKENDS = ["sqlite", pytest.param("postgresql", marks=pytest.mark.skipif(not POSTGRES_URL, reason="no PostgreSQL"))]


@contextmanager
def scratch_engine(backend: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncEngine]:
    """An engine on fresh, empty tables that ``database.init_db`` will use; the tables are dropped afterwards."""
    monkeypatch.setattr(database, "Base", SimpleNamespace(metadata=User.metadata))  # other tests reload the module
    if backend == "sqlite":
        made = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    else:
        made = create_async_engine(str(POSTGRES_URL), poolclass=NullPool)  # each asyncio.run is its own loop

    async def create() -> None:
        async with made.begin() as conn:
            await conn.run_sync(User.metadata.drop_all)
            await conn.run_sync(User.metadata.create_all)

    async def drop() -> None:
        async with made.begin() as conn:
            await conn.run_sync(User.metadata.drop_all)
        await made.dispose()

    asyncio.run(create())
    monkeypatch.setattr(database, "engine", made)
    try:
        yield made
    finally:
        asyncio.run(drop())
