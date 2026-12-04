"""One provider account can never link to two users: start-up adds a unique index and refuses existing duplicates.

Runs on SQLite always, and on PostgreSQL too when ``VTT_TEST_POSTGRES_URL`` is set (see ``tests/migration_db.py``).
"""

import asyncio
from collections.abc import Iterator

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.migration_db import BACKENDS, insert_old_account, scratch_engine
from vtt_server import database

INDEX = "uq_users_oauth_provider_subject"


@pytest.fixture(params=BACKENDS)
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncEngine]:
    """A database as an older server left it: the tables exist, the unique index does not."""
    with scratch_engine(request.param, monkeypatch) as made:

        async def drop_index() -> None:
            async with made.begin() as conn:
                await conn.execute(text(f"DROP INDEX IF EXISTS {INDEX}"))

        asyncio.run(drop_index())
        yield made


def seed(engine: AsyncEngine, accounts: list[tuple[str, str | None, str | None]]) -> None:
    async def write() -> None:
        async with engine.begin() as conn:
            for email, provider, subject in accounts:
                await insert_old_account(conn, email)
                await conn.execute(
                    text("UPDATE users SET oauth_provider = :p, oauth_subject = :s WHERE email = :e"),
                    {"p": provider, "s": subject, "e": email},
                )

    asyncio.run(write())


def index_names(engine: AsyncEngine) -> set[str]:
    async def read() -> set[str]:
        async with engine.connect() as conn:
            return await conn.run_sync(lambda c: {i["name"] for i in inspect(c).get_indexes("users")})

    return asyncio.run(read())


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_start_up_adds_the_unique_index_and_keeps_every_account(engine: AsyncEngine) -> None:
    seed(engine, [("a@example.com", "google", "g-1"), ("b@example.com", "github", "g-1"), ("c@example.com", None, None)])
    asyncio.run(database.init_db())
    assert INDEX in index_names(engine)
    assert asyncio.run(_count(engine)) == 3


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_the_index_ignores_accounts_with_no_subject(engine: AsyncEngine) -> None:
    seed(engine, [("a@example.com", "google", None), ("b@example.com", "google", None), ("c@example.com", None, None)])
    asyncio.run(database.init_db())  # legacy OAuth rows and password accounts share NULL subjects
    assert INDEX in index_names(engine)


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_the_index_refuses_a_second_user_on_the_same_provider_account(engine: AsyncEngine) -> None:
    seed(engine, [("a@example.com", "google", "g-1")])
    asyncio.run(database.init_db())
    with pytest.raises(IntegrityError):
        seed(engine, [("b@example.com", "google", "g-1")])


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_duplicate_provider_accounts_refuse_start_up_and_change_nothing(engine: AsyncEngine) -> None:
    seed(
        engine,
        [
            ("a@example.com", "google", "g-1"),
            ("b@example.com", "google", "g-1"),
            ("c@example.com", "github", "g-1"),
            ("d@example.com", "google", "g-2"),
        ],
    )
    with pytest.raises(database.OAuthSubjectConflictError) as refused:
        asyncio.run(database.init_db())
    message = str(refused.value)
    assert "google: accounts 1, 2" in message
    assert "github" not in message
    assert "g-2" not in message
    assert INDEX not in index_names(engine)


async def _count(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(text("SELECT count(*) FROM users"))).scalar_one()
