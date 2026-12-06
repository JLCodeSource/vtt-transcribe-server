"""Scratch databases for the start-up migration tests: SQLite always, PostgreSQL when one is available.

Set ``VTT_TEST_POSTGRES_URL`` to an empty scratch database (``postgresql+asyncpg://user:password@host/db``) to run the
PostgreSQL variants too; their tables are created and dropped again.
"""

import asyncio
import os
from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool, StaticPool

from vtt_server import database
from vtt_server.models import User

POSTGRES_URL = os.getenv("VTT_TEST_POSTGRES_URL")
BACKENDS = ["sqlite", pytest.param("postgresql", marks=pytest.mark.skipif(not POSTGRES_URL, reason="no PostgreSQL"))]


def engine_for(backend: str) -> AsyncEngine:
    """A fresh engine on private in-memory SQLite (``"sqlite"``) or on the scratch PostgreSQL (``"postgresql"``)."""
    if backend == "sqlite":
        return create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    return create_async_engine(str(POSTGRES_URL), poolclass=NullPool)  # each asyncio.run is its own event loop


@contextmanager
def scratch_engine(backend: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncEngine]:
    """An engine on fresh, empty tables that ``database.init_db`` will use; the tables are dropped afterwards."""
    monkeypatch.setattr(database, "Base", SimpleNamespace(metadata=User.metadata))  # other tests reload the module
    made = engine_for(backend)

    async def create() -> None:
        async with made.begin() as conn:
            await conn.run_sync(User.metadata.drop_all)
            await conn.run_sync(User.metadata.create_all)
            await conn.execute(text("INSERT INTO tiers (name) VALUES ('basic')"))  # users.tier_name refers to it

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


async def insert_old_account(conn: AsyncConnection, email: str, *, admin: bool = False, username: str | None = None) -> None:
    """Insert an account the way a database from before a column existed holds one: only the columns every version has."""
    await conn.execute(
        text(
            "INSERT INTO users (email, username, hashed_password, is_active, is_superuser, must_change_password, "
            "notify_job_ready) VALUES (:email, :username, 'x', true, :admin, false, true)"
        ),
        {"email": email, "username": username or email, "admin": admin},
    )


def user_columns(sync_conn: Any) -> set[str]:
    """The names of the columns ``users`` has now (use through ``conn.run_sync``)."""
    return {c["name"] for c in inspect(sync_conn).get_columns("users")}
