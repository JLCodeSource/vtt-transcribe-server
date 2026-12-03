"""The command-line admin helpers name accounts by email, in any letter case."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.conftest import OpenDb
from vtt_server import manage
from vtt_server.models import User


@pytest.fixture
def maker(memory_db: OpenDb, monkeypatch: pytest.MonkeyPatch) -> async_sessionmaker[AsyncSession]:
    async def seed(db: AsyncSession) -> None:
        db.add(User(email="admin@example.com", hashed_password="x", is_superuser=True))
        db.add(User(email="alice@example.com", hashed_password="x"))
        await db.commit()

    async def no_init() -> None:
        return None

    opened = memory_db(seed)
    monkeypatch.setattr(manage, "AsyncSessionLocal", opened)
    monkeypatch.setattr(manage, "init_db", no_init)
    return opened


def is_admin(maker: async_sessionmaker[AsyncSession], email: str) -> bool:
    import asyncio

    async def read() -> bool:
        async with maker() as db:
            return (await db.execute(select(User.is_superuser).where(User.email == email))).scalar_one()

    return asyncio.run(read())


def test_promote_and_demote_take_the_email_in_any_case(
    maker: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
) -> None:
    assert manage.main(["promote", " Alice@Example.COM "]) == 0
    assert is_admin(maker, "alice@example.com") is True
    assert capsys.readouterr().out == "alice@example.com: administrator = True\n"
    assert manage.main(["demote", "alice@example.com"]) == 0
    assert is_admin(maker, "alice@example.com") is False


def test_an_unknown_email_is_reported(maker: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]) -> None:  # noqa: ARG001
    assert manage.main(["promote", "nobody@example.com"]) == 1
    assert capsys.readouterr().err == "No such user: nobody@example.com\n"


def test_list_shows_id_email_and_flags(maker: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]) -> None:  # noqa: ARG001
    assert manage.main(["list"]) == 0
    assert capsys.readouterr().out.splitlines() == ["1\tadmin@example.com\tadmin", "2\talice@example.com\t"]


def test_promoting_a_pending_account_approves_it(maker: async_sessionmaker[AsyncSession]) -> None:
    import asyncio

    async def make_pending() -> None:
        async with maker() as db:
            db.add(User(email="carol@example.com", hashed_password="x", approval="pending"))
            await db.commit()

    async def approval() -> str:
        async with maker() as db:
            return (await db.execute(select(User.approval).where(User.email == "carol@example.com"))).scalar_one()

    asyncio.run(make_pending())
    assert manage.main(["promote", "carol@example.com"]) == 0
    assert asyncio.run(approval()) == "approved"
