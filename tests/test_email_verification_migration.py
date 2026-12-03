"""Start-up gives databases made before email verification an ``email_verified`` column, with every existing account verified.

Nobody who could sign in before is locked out. Runs on SQLite always, and on PostgreSQL too when
``VTT_TEST_POSTGRES_URL`` is set (see ``tests/migration_db.py``).
"""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.migration_db import BACKENDS, insert_old_account, scratch_engine
from vtt_server import database


@pytest.fixture(params=BACKENDS)
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncEngine]:
    """A database shaped like one from before verification: today's tables, minus its columns, holding two accounts."""
    with scratch_engine(request.param, monkeypatch) as made:

        async def make_old() -> None:
            async with made.begin() as conn:
                for column in ("email_verified", "verification_token_hash", "verification_expires_at"):
                    await conn.execute(text(f"ALTER TABLE users DROP COLUMN {column}"))
                for email, admin in (("admin@example.com", True), ("alice@example.com", False)):
                    await insert_old_account(conn, email, admin=admin)

        asyncio.run(make_old())
        yield made


def _user_columns(sync_conn: Any) -> set[str]:
    return {c["name"] for c in inspect(sync_conn).get_columns("users")}


def _state(engine: AsyncEngine) -> tuple[set[str], list[tuple[Any, ...]]]:
    async def read() -> tuple[set[str], list[tuple[Any, ...]]]:
        async with engine.connect() as conn:
            columns = await conn.run_sync(_user_columns)
            if "email_verified" not in columns:
                return columns, []
            result = await conn.execute(text("SELECT email, email_verified, verification_token_hash FROM users ORDER BY id"))
            return columns, [tuple(r) for r in result.all()]

    return asyncio.run(read())


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_existing_accounts_count_as_verified_after_start_up(engine: AsyncEngine) -> None:
    asyncio.run(database.init_db())
    columns, accounts = _state(engine)
    assert {"email_verified", "verification_token_hash", "verification_expires_at"} <= columns
    assert accounts == [("admin@example.com", True, None), ("alice@example.com", True, None)]


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_a_second_start_up_changes_nothing(engine: AsyncEngine) -> None:
    asyncio.run(database.init_db())
    before = _state(engine)
    asyncio.run(database.init_db())
    assert _state(engine) == before
