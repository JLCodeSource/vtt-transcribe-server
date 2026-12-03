"""Start-up gives databases made before tiers a ``tiers`` table holding the default tier, and ``users.tier_name``
(every existing account is on the default tier).

Runs on SQLite always, and on PostgreSQL too when ``VTT_TEST_POSTGRES_URL`` is set (see ``tests/migration_db.py``).
"""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Column, MetaData, Table, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.migration_db import BACKENDS, scratch_engine
from vtt_server import database
from vtt_server.models import User

NEW_COLUMNS = {"tier_name", "override_retention_mode", "override_retention_days"}


def _old_users_table() -> Table:
    """``users`` as it was before tiers: today's columns without the new ones."""
    columns = [
        Column(
            c.name, c.type, nullable=c.nullable, primary_key=c.primary_key, unique=c.unique, server_default=c.server_default
        )
        for c in User.__table__.columns
        if c.name not in NEW_COLUMNS
    ]
    return Table("users", MetaData(), *columns)


@pytest.fixture(params=BACKENDS)
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncEngine]:
    """A database shaped like one from before tiers: no ``tiers`` table, no ``users.tier_name``, two accounts."""
    with scratch_engine(request.param, monkeypatch) as made:

        async def make_old() -> None:
            async with made.begin() as conn:
                await conn.run_sync(User.metadata.drop_all)  # SQLite cannot drop a column that has a foreign key
                await conn.run_sync(_old_users_table().create)
                for email in ("admin@example.com", "alice@example.com"):
                    await conn.execute(
                        text(
                            "INSERT INTO users (email, username, hashed_password, is_active, is_superuser, "
                            "must_change_password, notify_job_ready) VALUES (:email, :email, 'x', true, false, false, true)"
                        ),
                        {"email": email},
                    )

        asyncio.run(make_old())
        yield made


def _state(engine: AsyncEngine) -> tuple[set[str], list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """The users' columns, the users' tier names, and the tiers (name, storage, retention mode, retention days, buffer)."""

    async def read() -> tuple[set[str], list[tuple[Any, ...]], list[tuple[Any, ...]]]:
        async with engine.connect() as conn:
            columns = await conn.run_sync(lambda c: {col["name"] for col in inspect(c).get_columns("users")})
            if "tier_name" not in columns or "tiers" not in await conn.run_sync(lambda c: inspect(c).get_table_names()):
                return columns, [], []
            users = await conn.execute(text("SELECT email, tier_name FROM users ORDER BY id"))
            tiers = await conn.execute(
                text("SELECT name, storage_bytes, retention_mode, retention_days, buffer_bytes FROM tiers ORDER BY id")
            )
            return columns, [tuple(r) for r in users.all()], [tuple(r) for r in tiers.all()]

    return asyncio.run(read())


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_start_up_adds_the_default_tier_and_leaves_accounts_on_it(engine: AsyncEngine) -> None:
    asyncio.run(database.init_db())
    columns, users, tiers = _state(engine)
    assert columns >= NEW_COLUMNS
    assert users == [("admin@example.com", "basic"), ("alice@example.com", "basic")]
    assert tiers == [("basic", None, None, None, None)]


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_a_second_start_up_changes_nothing(engine: AsyncEngine) -> None:
    asyncio.run(database.init_db())
    before = _state(engine)
    asyncio.run(database.init_db())
    assert _state(engine) == before
