"""Start-up folds every stored email to its login form, keeps every account and job, and refuses case duplicates.

Runs on SQLite always, and on PostgreSQL too when ``VTT_TEST_POSTGRES_URL`` names an empty scratch database
(``postgresql+asyncpg://user:password@host/db``): the tables are created and dropped again.
"""

import asyncio
import os
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool, StaticPool

from vtt_server import database
from vtt_server.models import User

POSTGRES_URL = os.getenv("VTT_TEST_POSTGRES_URL")
BACKENDS = ["sqlite", pytest.param("postgresql", marks=pytest.mark.skipif(not POSTGRES_URL, reason="no PostgreSQL"))]

# Accounts as a 0.3.0 server stored them: a username each, emails exactly as typed at sign-up.
OLD_ACCOUNTS = [
    (1, "Admin@Example.com", "admin"),
    (2, " alice@example.com", "alice"),
    (3, "BOB@EXAMPLE.ORG ", "bob"),
    (4, "carol@example.com", "carol"),
]


@pytest.fixture(params=BACKENDS)
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[AsyncEngine]:
    monkeypatch.setattr(database, "Base", SimpleNamespace(metadata=User.metadata))  # other tests reload the module
    if request.param == "sqlite":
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
    yield made
    asyncio.run(drop())


def seed(engine: AsyncEngine, accounts: list[tuple[int, str, str]]) -> None:
    """Insert accounts in order on a fresh table, so the database numbers them 1, 2, ... as the tuples say."""

    async def write() -> None:
        async with engine.begin() as conn:
            for user_id, email, username in accounts:
                await conn.execute(
                    text(
                        "INSERT INTO users (email, username, hashed_password, is_active, is_superuser, "
                        "must_change_password, notify_job_ready) VALUES (:email, :username, 'x', true, false, "
                        "false, true)"
                    ),
                    {"email": email, "username": username},
                )
                await conn.execute(
                    text(
                        "INSERT INTO transcription_jobs (job_id, user_id, filename, status, with_diarization) "
                        "VALUES (:job, :id, 'f.mp3', 'completed', false)"
                    ),
                    {"job": f"job-{user_id}", "id": user_id},
                )

    asyncio.run(write())


def rows(engine: AsyncEngine, sql: str) -> list[Any]:
    async def read() -> list[Any]:
        async with engine.connect() as conn:
            return [tuple(r) for r in (await conn.execute(text(sql))).all()]

    return asyncio.run(read())


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_existing_emails_are_folded_and_every_account_keeps_its_jobs(engine: AsyncEngine) -> None:
    seed(engine, OLD_ACCOUNTS)
    asyncio.run(database.init_db())
    assert rows(engine, "SELECT id, email, username FROM users ORDER BY id") == [
        (1, "admin@example.com", "admin"),
        (2, "alice@example.com", "alice"),
        (3, "bob@example.org", "bob"),
        (4, "carol@example.com", "carol"),
    ]
    assert rows(engine, "SELECT user_id, job_id FROM transcription_jobs ORDER BY user_id") == [
        (1, "job-1"),
        (2, "job-2"),
        (3, "job-3"),
        (4, "job-4"),
    ]


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_folding_twice_changes_nothing(engine: AsyncEngine) -> None:
    seed(engine, OLD_ACCOUNTS)
    asyncio.run(database.init_db())
    before = rows(engine, "SELECT id, email, username FROM users ORDER BY id")
    asyncio.run(database.init_db())
    assert rows(engine, "SELECT id, email, username FROM users ORDER BY id") == before


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_emails_differing_only_in_case_refuse_start_up_and_change_nothing(engine: AsyncEngine) -> None:
    seed(engine, [*OLD_ACCOUNTS, (5, "ALICE@example.com", "alice2"), (6, "Bob@Example.org", "bob2")])
    with pytest.raises(database.EmailCaseConflictError) as refused:
        asyncio.run(database.init_db())
    message = str(refused.value)
    assert "alice@example.com: accounts 2, 5" in message
    assert "bob@example.org: accounts 3, 6" in message
    assert "carol" not in message
    assert rows(engine, "SELECT email FROM users WHERE id IN (1, 5) ORDER BY id") == [
        ("Admin@Example.com",),
        ("ALICE@example.com",),
    ]


@pytest.mark.parametrize("engine", BACKENDS, indirect=True)
def test_a_new_account_fits_a_table_that_still_requires_a_username(engine: AsyncEngine) -> None:
    seed(engine, OLD_ACCOUNTS)
    asyncio.run(database.init_db())

    async def add() -> None:
        async with async_sessionmaker(engine)() as db:
            db.add(User(email="dave@example.com", hashed_password="x"))
            db.add(User(email="erin@example.com", hashed_password="x"))
            await db.commit()

    asyncio.run(add())
    usernames = rows(engine, "SELECT username FROM users WHERE id > 4")
    assert len({u for (u,) in usernames}) == 2  # unique placeholders
