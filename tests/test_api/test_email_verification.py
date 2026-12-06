"""Password sign-up proves the email: a single-use, time-limited link, stored hashed; unverified accounts cannot sign in."""

import asyncio
import hashlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD, confirm_email
from vtt_server.app import app
from vtt_server.auth import get_password_hash
from vtt_server.models import User

NEW = {"email": "carol@example.com", "password": PASSWORD}
CONFIRM = "Confirm your VTT Transcribe email address"


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch) -> TestClient:  # noqa: ARG001
    monkeypatch.setenv("VTT_PUBLIC_URL", "https://vtt.test")
    return TestClient(app)


def body_of(message: Any) -> str:
    return str(message.get_body(preferencelist=("plain",)).get_content())


def link_token(message: Any) -> str:
    """The token in the verification link of ``message``."""
    found = re.search(r"https://vtt\.test/#verify-email=([\w-]+)", body_of(message))
    assert found, body_of(message)
    return found.group(1)


def confirmations(smtp: list[Any], email: str = "carol@example.com") -> list[Any]:
    return [m for m in smtp if str(m["To"]) == email and m["Subject"] == CONFIRM]


def stored(three_users: async_sessionmaker[AsyncSession], email: str = "carol@example.com") -> User:
    async def read() -> User:
        async with three_users() as db:
            return (await db.execute(select(User).where(User.email == email))).scalar_one()

    return asyncio.run(read())


def test_sign_up_sends_a_link_and_leaves_the_account_unverified(
    client: TestClient, smtp: list[Any], three_users: async_sessionmaker[AsyncSession]
) -> None:
    r = client.post("/auth/register", json=NEW)
    assert r.status_code == 202
    (message,) = confirmations(smtp)
    token = link_token(message)
    user = stored(three_users)
    assert user.email_verified is False
    assert user.verification_token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert token != user.verification_token_hash
    assert user.verification_expires_at is not None


def sign_in(client: TestClient, password: str = PASSWORD) -> Any:
    return client.post("/auth/token", data={"username": "carol@example.com", "password": password})


def _add_unverified(three_users: async_sessionmaker[AsyncSession], email: str, age: timedelta, **fields: Any) -> None:
    """Add an unverified account ``age`` old (with a throwaway password hash unless ``hashed_password`` is given)."""
    fields.setdefault("hashed_password", "x")

    async def add() -> None:
        async with three_users() as db:
            db.add(User(email=email, email_verified=False, created_at=datetime.now(UTC) - age, **fields))
            await db.commit()

    asyncio.run(add())


def legacy_unverified(three_users: async_sessionmaker[AsyncSession]) -> None:
    """An unverified account that has a real password: one made before the link chose the password (or by an operator)."""
    _add_unverified(three_users, "carol@example.com", timedelta(0), hashed_password=get_password_hash(PASSWORD))


def test_an_unverified_account_cannot_sign_in_and_is_told_to_check_its_email(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    legacy_unverified(three_users)
    r = sign_in(client)
    assert r.status_code == 403
    assert r.json()["detail"] == "Check your email: confirm your address with the link we sent before signing in."


def test_a_wrong_password_on_an_unverified_account_is_still_a_plain_401(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    legacy_unverified(three_users)
    assert sign_in(client, "not-the-password").status_code == 401


def verify(client: TestClient, token: str) -> Any:
    return client.post("/auth/verify-email", json={"token": token, "password": PASSWORD})


def test_the_link_verifies_the_account_once_and_then_sign_in_works(client: TestClient, smtp: list[Any]) -> None:
    client.post("/auth/register", json=NEW)
    token = link_token(confirmations(smtp)[0])
    assert verify(client, token).status_code == 200
    assert sign_in(client).status_code == 200
    again = verify(client, token)
    assert again.status_code == 400
    assert again.json()["detail"] == "This link is not valid or has expired. Ask for a new one."


def test_an_unknown_token_is_refused(client: TestClient) -> None:
    assert verify(client, "no-such-token").status_code == 400


def expire_link(three_users: async_sessionmaker[AsyncSession]) -> None:
    async def expire() -> None:
        async with three_users() as db:
            user = (await db.execute(select(User).where(User.email == "carol@example.com"))).scalar_one()
            user.verification_expires_at = datetime.now(UTC) - timedelta(minutes=1)
            await db.commit()

    asyncio.run(expire())


def test_an_expired_link_does_not_verify_the_account(
    client: TestClient, smtp: list[Any], three_users: async_sessionmaker[AsyncSession]
) -> None:
    client.post("/auth/register", json=NEW)
    token = link_token(confirmations(smtp)[0])
    expire_link(three_users)
    assert verify(client, token).status_code == 400
    assert stored(three_users).email_verified is False


def test_the_administrators_hear_of_the_request_once_the_email_is_confirmed(client: TestClient, smtp: list[Any]) -> None:
    client.post("/auth/register", json=NEW)
    assert [m for m in smtp if m["Subject"] == "New VTT Transcribe account request"] == []
    assert [m for m in smtp if "waiting" in m["Subject"]] == []
    confirm_email(client, smtp, "carol@example.com")
    assert [str(m["To"]) for m in smtp if m["Subject"] == "New VTT Transcribe account request"] == ["admin@example.com"]
    assert [str(m["To"]) for m in smtp if "waiting" in m["Subject"]] == ["carol@example.com"]


def test_without_a_public_url_the_message_carries_the_bare_token(
    client: TestClient, smtp: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VTT_PUBLIC_URL")
    client.post("/auth/register", json=NEW)
    confirm_email(client, smtp, "carol@example.com")
    assert sign_in(client).status_code == 200


def resend(client: TestClient, email: str = "carol@example.com") -> Any:
    return client.post("/auth/resend-verification", json={"email": email})


def test_an_expired_link_can_be_replaced_with_a_new_one(
    client: TestClient, smtp: list[Any], three_users: async_sessionmaker[AsyncSession]
) -> None:
    client.post("/auth/register", json=NEW)
    old = link_token(confirmations(smtp)[0])
    expire_link(three_users)
    assert resend(client).status_code == 202
    new = link_token(confirmations(smtp)[-1])
    assert new != old
    assert verify(client, old).status_code == 400
    assert verify(client, new).status_code == 200
    assert sign_in(client).status_code == 200


@pytest.mark.parametrize("email", ["nobody@example.com", "alice@example.com"], ids=["unknown", "verified"])
def test_resending_says_the_same_and_sends_nothing_for_an_unknown_or_verified_address(
    client: TestClient, smtp: list[Any], email: str
) -> None:
    assert resend(client, email).status_code == 202
    assert confirmations(smtp, email) == []


def test_resending_is_rate_limited_per_address(client: TestClient, smtp: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from vtt_server.routes.auth import resend_limiter

    monkeypatch.setenv("VTT_VERIFY_RESEND_LIMIT", "2")
    resend_limiter.reset("carol@example.com")
    client.post("/auth/register", json=NEW)
    assert [resend(client).status_code for _ in range(3)] == [202, 202, 429]
    assert len(confirmations(smtp)) == 3  # the sign-up's, and two resends
    resend_limiter.reset("carol@example.com")


def _purge(three_users: async_sessionmaker[AsyncSession]) -> int:
    from vtt_server import email_verification

    async def purge() -> int:
        async with three_users() as db:
            return await email_verification.purge_unverified(db)

    return asyncio.run(purge())


def _emails(three_users: async_sessionmaker[AsyncSession]) -> set[str]:
    async def read() -> set[str]:
        async with three_users() as db:
            return set((await db.execute(select(User.email))).scalars())

    return asyncio.run(read())


def test_old_unverified_accounts_expire_and_nothing_else_does(
    three_users: async_sessionmaker[AsyncSession],
) -> None:
    _add_unverified(three_users, "old@example.com", timedelta(days=8))
    _add_unverified(three_users, "fresh@example.com", timedelta(days=1))
    _add_unverified(three_users, "oldoauth@example.com", timedelta(days=30), oauth_provider="google")

    assert _purge(three_users) == 1
    left = _emails(three_users)
    assert "old@example.com" not in left
    assert {
        "fresh@example.com",
        "oldoauth@example.com",
        "alice@example.com",
        "admin@example.com",
    } <= left  # verified ones stay


def test_the_expiry_can_be_switched_off(
    three_users: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VTT_UNVERIFIED_ACCOUNT_DAYS", "0")
    _add_unverified(three_users, "old@example.com", timedelta(days=80))

    assert _purge(three_users) == 0
    assert "old@example.com" in _emails(three_users)


def test_the_background_sweep_expires_unverified_accounts(
    three_users: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from vtt_server import app as app_module
    from vtt_server import database

    monkeypatch.setattr(database, "AsyncSessionLocal", three_users)
    _add_unverified(three_users, "old@example.com", timedelta(days=8))
    asyncio.run(app_module._expire_unverified())
    assert "old@example.com" not in _emails(three_users)
