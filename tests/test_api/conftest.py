"""Fixtures shared by the access-control tests: three users (admin, alice, bob) and an isolated job table."""

from collections.abc import AsyncGenerator, Iterator

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.conftest import OpenDb
from vtt_server.app import app
from vtt_server.auth import get_password_hash
from vtt_server.database import get_db
from vtt_server.models import User
from vtt_server.routes.transcription import jobs

PASSWORD = "correct-horse-battery"


@pytest.fixture
def three_users(memory_db: OpenDb) -> Iterator[async_sessionmaker[AsyncSession]]:
    """An in-memory database holding admin (id 1), alice (2) and bob (3), wired into the app, with ``jobs`` emptied."""

    async def seed(db: AsyncSession) -> None:
        hashed = get_password_hash(PASSWORD)
        db.add(User(username="admin", email="admin@example.com", hashed_password=hashed, is_superuser=True))
        db.add(User(username="alice", email="alice@example.com", hashed_password=hashed))
        db.add(User(username="bob", email="bob@example.com", hashed_password=hashed))
        await db.commit()

    maker = memory_db(seed)

    async def override() -> AsyncGenerator[AsyncSession, None]:
        async with maker() as db:
            yield db

    app.dependency_overrides[get_db] = override
    saved = dict(jobs)
    jobs.clear()
    try:
        yield maker
    finally:
        jobs.clear()
        jobs.update(saved)
        app.dependency_overrides.clear()
