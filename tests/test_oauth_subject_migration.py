"""Databases made before ``users.oauth_subject`` existed gain the column on start-up and keep every row.

Runs on SQLite always, and on PostgreSQL too when ``VTT_TEST_POSTGRES_URL`` names an empty scratch database.
"""

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool, StaticPool

from tests.conftest import POSTGRES_URL

BACKENDS = ["sqlite", pytest.param("postgresql", marks=pytest.mark.skipif(not POSTGRES_URL, reason="no PostgreSQL"))]

OLD_USERS = """
CREATE TABLE users (
    id INTEGER PRIMARY KEY, email VARCHAR(255) NOT NULL, username VARCHAR(100) NOT NULL,
    hashed_password VARCHAR(255) NOT NULL, is_active BOOLEAN NOT NULL, is_superuser BOOLEAN NOT NULL,
    must_change_password BOOLEAN NOT NULL DEFAULT false, notify_job_ready BOOLEAN NOT NULL DEFAULT true,
    oauth_provider VARCHAR(50), created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP NOT NULL
)
"""


@pytest.mark.parametrize("backend", BACKENDS)
def test_the_subject_column_is_added_to_an_existing_users_table(backend: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Characterisation: the forward-only column migration already covers the new nullable column."""
    from vtt_server import database
    from vtt_server.models import User

    monkeypatch.setattr(database, "Base", SimpleNamespace(metadata=User.metadata))  # other tests reload the module

    async def run() -> tuple[set[str], object]:
        if backend == "sqlite":
            engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        else:
            engine = create_async_engine(str(POSTGRES_URL), poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(User.metadata.drop_all)  # a scratch PostgreSQL may hold another test's tables
                await conn.execute(text(OLD_USERS))
                await conn.execute(
                    text(
                        "INSERT INTO users (id, email, username, hashed_password, is_active, is_superuser, oauth_provider) "
                        "VALUES (1, 'old@example.com', 'oauth-google-old', 'x', true, false, 'google')"
                    )
                )
                await conn.run_sync(database._add_missing_columns)
                columns = await conn.run_sync(lambda c: {col["name"] for col in inspect(c).get_columns("users")})
                subject = (await conn.execute(text("SELECT oauth_subject FROM users WHERE id = 1"))).scalar_one()
            return columns, subject
        finally:
            async with engine.begin() as conn:
                await conn.execute(text("DROP TABLE IF EXISTS users"))
            await engine.dispose()

    columns, subject = asyncio.run(run())
    assert "oauth_subject" in columns
    assert subject is None  # the row is kept, and links itself on the account's next verified sign-in
