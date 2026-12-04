"""The command-line admin helpers name accounts by email, in any letter case."""

import asyncio
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.conftest import OpenDb
from vtt_server import manage
from vtt_server.models import User


async def _no_init() -> None:
    return None


def point_manage_at(monkeypatch: pytest.MonkeyPatch, opened: async_sessionmaker[AsyncSession]) -> None:
    """Make the CLI use the in-memory database and skip creating tables on the real engine."""
    monkeypatch.setattr(manage, "AsyncSessionLocal", opened)
    monkeypatch.setattr(manage, "init_db", _no_init)


@pytest.fixture
def maker(memory_db: OpenDb, monkeypatch: pytest.MonkeyPatch) -> async_sessionmaker[AsyncSession]:
    async def seed(db: AsyncSession) -> None:
        db.add(User(email="admin@example.com", hashed_password="x", is_superuser=True))
        db.add(User(email="alice@example.com", hashed_password="x"))
        await db.commit()

    opened = memory_db(seed)
    point_manage_at(monkeypatch, opened)
    return opened


def account_field(maker: async_sessionmaker[AsyncSession], email: str, column: Any) -> Any:
    """One stored value of the account with this email."""

    async def read() -> Any:
        async with maker() as db:
            return (await db.execute(select(column).where(User.email == email))).scalar_one()

    return asyncio.run(read())


def add_account(maker: async_sessionmaker[AsyncSession], email: str, approval: str) -> None:
    async def add() -> None:
        async with maker() as db:
            db.add(User(email=email, hashed_password="x", approval=approval))
            await db.commit()

    asyncio.run(add())


def is_admin(maker: async_sessionmaker[AsyncSession], email: str) -> bool:
    return bool(account_field(maker, email, User.is_superuser))


def test_promote_and_demote_take_the_email_in_any_case(
    maker: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
) -> None:
    assert manage.main(["promote", " Alice@Example.COM "]) == 0
    assert is_admin(maker, "alice@example.com") is True
    assert capsys.readouterr().out == "alice@example.com: administrator = True\n"
    assert manage.main(["demote", "alice@example.com"]) == 0
    assert is_admin(maker, "alice@example.com") is False


@pytest.mark.usefixtures("maker")
def test_an_unknown_email_is_reported(capsys: pytest.CaptureFixture[str]) -> None:
    assert manage.main(["promote", "nobody@example.com"]) == 1
    assert capsys.readouterr().err == "No such user: nobody@example.com\n"


@pytest.mark.usefixtures("maker")
def test_list_shows_id_email_and_flags(capsys: pytest.CaptureFixture[str]) -> None:
    assert manage.main(["list"]) == 0
    assert capsys.readouterr().out.splitlines() == ["1\tadmin@example.com\tadmin", "2\talice@example.com\t"]


def test_promoting_a_pending_account_approves_it(maker: async_sessionmaker[AsyncSession]) -> None:
    add_account(maker, "carol@example.com", "pending")
    assert manage.main(["promote", "carol@example.com"]) == 0
    assert account_field(maker, "carol@example.com", User.approval) == "approved"


def test_list_marks_pending_accounts(maker: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]) -> None:
    add_account(maker, "carol@example.com", "pending")
    assert manage.main(["list"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "1\tadmin@example.com\tadmin",
        "2\talice@example.com\t",
        "3\tcarol@example.com\tpending",
    ]


def test_approve_approves_a_pending_account(
    maker: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
) -> None:
    add_account(maker, "carol@example.com", "pending")
    assert manage.main(["approve", " Carol@Example.COM "]) == 0
    assert account_field(maker, "carol@example.com", User.approval) == "approved"
    assert account_field(maker, "carol@example.com", User.is_superuser) is False
    assert capsys.readouterr().out == "carol@example.com: approved\n"


@pytest.mark.usefixtures("maker")
def test_approve_refuses_an_account_that_is_not_waiting(capsys: pytest.CaptureFixture[str]) -> None:
    assert manage.main(["approve", "alice@example.com"]) == 1
    assert capsys.readouterr().err == "No pending request for alice@example.com\n"


def test_demote_refuses_the_last_active_administrator(
    maker: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
) -> None:
    assert manage.main(["demote", "admin@example.com"]) == 1
    assert capsys.readouterr().err == "Cannot demote the last active administrator: admin@example.com\n"
    assert is_admin(maker, "admin@example.com") is True


def test_demote_allows_an_administrator_while_another_active_one_remains(maker: async_sessionmaker[AsyncSession]) -> None:
    assert manage.main(["promote", "alice@example.com"]) == 0
    assert manage.main(["demote", "admin@example.com"]) == 0
    assert is_admin(maker, "admin@example.com") is False


def test_an_inactive_administrator_does_not_count_as_another(maker: async_sessionmaker[AsyncSession]) -> None:
    async def deactivate_alice() -> None:
        async with maker() as db:
            alice = (await db.execute(select(User).where(User.email == "alice@example.com"))).scalar_one()
            alice.is_superuser, alice.is_active = True, False
            await db.commit()

    asyncio.run(deactivate_alice())
    assert manage.main(["demote", "admin@example.com"]) == 1
    assert is_admin(maker, "admin@example.com") is True


def test_list_marks_inactive_and_combined_flags_in_order(
    maker: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
) -> None:
    async def deactivate() -> None:
        async with maker() as db:
            for user in (await db.execute(select(User))).scalars():
                user.is_active = False
                if user.email == "alice@example.com":
                    user.approval = "pending"
            await db.commit()

    asyncio.run(deactivate())
    assert manage.main(["list"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "1\tadmin@example.com\tadmin inactive",
        "2\talice@example.com\tinactive pending",
    ]


def test_list_prints_nothing_when_there_are_no_accounts(
    memory_db: OpenDb, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def seed(db: AsyncSession) -> None:  # noqa: ARG001
        return None

    point_manage_at(monkeypatch, memory_db(seed))
    assert manage.main(["list"]) == 0
    assert capsys.readouterr().out == ""


def test_demote_reports_and_keeps_an_admin_approved(
    maker: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
) -> None:
    assert manage.main(["promote", "alice@example.com"]) == 0  # a second administrator, so demoting is allowed
    capsys.readouterr()
    assert manage.main(["demote", "admin@example.com"]) == 0
    assert capsys.readouterr().out == "admin@example.com: administrator = False\n"
    assert is_admin(maker, "admin@example.com") is False
    assert account_field(maker, "admin@example.com", User.approval) == "approved"


@pytest.mark.usefixtures("maker")
@pytest.mark.parametrize("command", ["demote", "approve"])
def test_an_unknown_email_is_reported_by_every_command_with_an_email(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert manage.main([command, "nobody@example.com"]) == 1
    assert capsys.readouterr().err == "No such user: nobody@example.com\n"


@pytest.mark.parametrize("argv", [[], ["frobnicate"], ["promote"], ["approve"]])
def test_bad_command_lines_exit_2_with_usage(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as raised:
        manage.main(argv)
    assert raised.value.code == 2
    assert capsys.readouterr().err.startswith("usage: python -m vtt_server.manage")


@pytest.mark.usefixtures("maker")
def test_running_the_module_exits_with_main_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import runpy
    import sys

    monkeypatch.setattr(sys, "argv", ["vtt_server.manage", "list"])
    monkeypatch.setattr("vtt_server.database.AsyncSessionLocal", manage.AsyncSessionLocal)
    monkeypatch.setattr("vtt_server.database.init_db", _no_init)
    with pytest.raises(SystemExit) as raised:
        runpy.run_path(manage.__file__, run_name="__main__")
    assert raised.value.code == 0
    assert "admin@example.com" in capsys.readouterr().out
