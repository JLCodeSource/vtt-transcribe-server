"""Start-up gives databases made before account approval an ``approval`` column, with every existing account approved.

Runs on SQLite always, and on PostgreSQL too when ``VTT_TEST_POSTGRES_URL`` is set (see ``tests/migration_db.py``).
"""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.migration_db import BACKENDS, scratch_engine
from vtt_server import database


@pytest.fixture(params=BACKENDS)
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncEngine]:
    """A database shaped like one from before approvals: today's tables, minus ``users.approval``, holding two accounts."""
    with scratch_engine(request.param, monkeypatch) as made:

        async def make_old() -> None:
            async with made.begin() as conn:
                await conn.execute(text("ALTER TABLE users DROP COLUMN approval"))
                for email, admin in (("admin@example.com", True), ("alice@example.com", False)):
                    await conn.execute(
                        text(
                            "INSERT INTO users (email, username, hashed_password, is_active, is_superuser, "
                            "must_change_password, notify_job_ready) VALUES (:email, :email, 'x', true, :admin, false, true)"
                        ),
                        {"email": email, "admin": admin},
                    )

        asyncio.run(make_old())
        yield made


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
