"""``get_db`` (the session dependency) and the parts of ``init_db`` that run on unusual databases."""

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.conftest import OpenDb
from vtt_server import database


async def _nothing(_db: AsyncSession) -> None:
    return None


def _drive(generator: AsyncGenerator[Any, None], *, raising: BaseException | None = None) -> Any:
    """Run the dependency like FastAPI does: take the session, then finish (or fail inside) the request."""

    async def run() -> Any:
        session = await anext(generator)
        if raising is not None:
            with pytest.raises(type(raising)):
                await generator.athrow(raising)
        else:
            with pytest.raises(StopAsyncIteration):
                await anext(generator)
        return session

    return asyncio.run(run())


class _Spy:
    """Stands in for a session maker's session and records what the dependency does with it."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __aenter__(self) -> "_Spy":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def commit(self) -> None:
        self.calls.append("commit")

    async def rollback(self) -> None:
        self.calls.append("rollback")

    async def close(self) -> None:
        self.calls.append("close")


def test_get_db_commits_then_closes_when_the_request_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    spy = _Spy()
    monkeypatch.setattr(database, "AsyncSessionLocal", lambda: spy)
    _drive(database.get_db())
    assert spy.calls == ["commit", "close"]


def test_get_db_rolls_back_and_re_raises_when_the_request_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    spy = _Spy()
    monkeypatch.setattr(database, "AsyncSessionLocal", lambda: spy)
    _drive(database.get_db(), raising=ValueError("boom"))
    assert spy.calls == ["rollback", "close"]


def test_get_db_hands_out_a_real_session(memory_db: OpenDb, monkeypatch: pytest.MonkeyPatch) -> None:
    maker: async_sessionmaker[AsyncSession] = memory_db(_nothing)
    monkeypatch.setattr(database, "AsyncSessionLocal", maker)
    assert isinstance(_drive(database.get_db()), AsyncSession)


def test_get_db_refuses_when_the_database_libraries_are_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(database, "AsyncSessionLocal", None)
    with pytest.raises(RuntimeError, match="Database dependencies not available"):
        asyncio.run(anext(database.get_db()))


def test_init_db_does_nothing_when_the_database_libraries_are_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(database, "engine", None)
    asyncio.run(database.init_db())


def test_folding_emails_skips_a_database_with_no_users_table() -> None:
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE unrelated (id INTEGER)"))
        database._fold_email_case(conn)  # noqa: SLF001
    engine.dispose()
