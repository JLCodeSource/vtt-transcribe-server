"""Start-up gives databases made before account approval an ``approval`` column, with every existing account approved.

Runs on SQLite always, and on PostgreSQL too when ``VTT_TEST_POSTGRES_URL`` names an empty scratch database
(``postgresql+asyncpg://user:password@host/db``): the tables are created and dropped again.
"""

import asyncio
import os
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool, StaticPool

from vtt_server import database
from vtt_server.models import User

POSTGRES_URL = os.getenv("VTT_TEST_POSTGRES_URL")
BACKENDS = ["sqlite", pytest.param("postgresql", marks=pytest.mark.skipif(not POSTGRES_URL, reason="no PostgreSQL"))]


@pytest.fixture(params=BACKENDS)
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncEngine]:
    """A database shaped like one from before approvals: today's tables, minus ``users.approval``, holding two accounts."""
    monkeypatch.setattr(database, "Base", SimpleNamespace(metadata=User.metadata))  # other tests reload the module
    if request.param == "sqlite":
        made = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    else:
        made = create_async_engine(str(POSTGRES_URL), poolclass=NullPool)  # each asyncio.run is its own loop

    async def create() -> None:
        async with made.begin() as conn:
            await conn.run_sync(User.metadata.drop_all)
            await conn.run_sync(User.metadata.create_all)
            if "approval" in await conn.run_sync(_user_columns):
                await conn.execute(text("ALTER TABLE users DROP COLUMN approval"))
            for email, admin in (("admin@example.com", True), ("alice@example.com", False)):
                await conn.execute(
                    text(
                        "INSERT INTO users (email, username, hashed_password, is_active, is_superuser, "
                        "must_change_password, notify_job_ready) VALUES (:email, :email, 'x', true, :admin, false, true)"
                    ),
                    {"email": email, "admin": admin},
                )

    async def drop() -> None:
        async with made.begin() as conn:
            await conn.run_sync(User.metadata.drop_all)
        await made.dispose()

    asyncio.run(create())
    monkeypatch.setattr(database, "engine", made)
    yield made
    asyncio.run(drop())


def _user_columns(sync_conn: Any) -> set[str]:
    return {c["name"] for c in inspect(sync_conn).get_columns("users")}


def _state(engine: AsyncEngine) -> tuple[set[str], list[tuple[Any, ...]]]:
    async def read() -> tuple[set[str], list[tuple[Any, ...]]]:
        async with engine.connect() as conn:
            columns = await conn.run_sync(_user_columns)
            if "approval" not in columns:
                return columns, []
            result = await conn.execute(text("SELECT email, approval FROM users ORDER BY id"))
            return columns, [tuple(r) for r in result.all()]

    return asyncio.run(read())


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_existing_accounts_are_approved_after_start_up(engine: AsyncEngine) -> None:
    asyncio.run(database.init_db())
    columns, accounts = _state(engine)
    assert "approval" in columns
    assert accounts == [("admin@example.com", "approved"), ("alice@example.com", "approved")]


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_a_second_start_up_changes_nothing(engine: AsyncEngine) -> None:
    asyncio.run(database.init_db())
    before = _state(engine)
    asyncio.run(database.init_db())
    assert _state(engine) == before
