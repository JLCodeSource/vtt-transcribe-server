"""An unverified password account must not block the real owner of the address (squatting)."""

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD, confirm_email
from tests.test_api.test_oauth_audit import FRONTEND, callback
from vtt_server.app import app
from vtt_server.models import User
from vtt_server.routes import oauth as oauth_routes

EMAIL = "carol@example.com"
SQUATTER = "squatter-password-1"
OWNER = "the-real-owners-password"


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch) -> TestClient:  # noqa: ARG001
    monkeypatch.setattr(oauth_routes, "FRONTEND_URL", FRONTEND)
    return TestClient(app)


def sign_up(client: TestClient, password: str) -> Any:
    return client.post("/auth/register", json={"email": EMAIL, "password": password})


def sign_in(client: TestClient, password: str) -> int:
    return int(client.post("/auth/token", data={"username": EMAIL, "password": password}).status_code)


def accounts(maker: async_sessionmaker[AsyncSession]) -> list[User]:
    async def read() -> list[User]:
        async with maker() as db:
            return list((await db.execute(select(User).where(User.email == EMAIL))).scalars())

    return asyncio.run(read())


def test_the_real_owner_signing_up_is_not_blocked_by_an_unverified_account(client: TestClient, smtp: list[Any]) -> None:
    assert sign_up(client, SQUATTER).status_code == 202
    assert sign_up(client, OWNER).status_code == 202
    confirm_email(client, smtp, EMAIL)
    assert sign_in(client, PASSWORD) == 200
    assert sign_in(client, SQUATTER) == 401


def test_the_earlier_link_stops_working_once_a_new_one_is_sent(
    client: TestClient, smtp: list[Any], three_users: async_sessionmaker[AsyncSession]
) -> None:
    sign_up(client, SQUATTER)
    first = next(m for m in smtp if str(m["To"]) == EMAIL)
    sign_up(client, OWNER)
    assert len(accounts(three_users)) == 1
    old = str(first.get_body(preferencelist=("plain",)).get_content()).split("Confirmation code: ")[-1].split()[0]
    assert client.post("/auth/verify-email", json={"token": old, "password": OWNER}).status_code == 400


def test_a_verified_account_still_cannot_be_signed_up_over(client: TestClient, smtp: list[Any]) -> None:
    sign_up(client, SQUATTER)
    confirm_email(client, smtp, EMAIL)
    assert sign_up(client, OWNER).status_code == 202  # the same answer as for any address: nothing reveals the account
    assert sign_in(client, PASSWORD) == 200
    assert sign_in(client, OWNER) == 401


def test_a_verified_oauth_sign_in_takes_over_an_unverified_password_account(
    client: TestClient, smtp: list[Any], three_users: async_sessionmaker[AsyncSession]
) -> None:
    sign_up(client, SQUATTER)
    location = callback(client, "google", {"userinfo": {"sub": "g-9", "email": EMAIL, "email_verified": True}})
    assert "#token=" in location
    (account,) = accounts(three_users)
    assert (account.oauth_provider, account.oauth_subject, account.email_verified) == ("google", "g-9", True)
    assert sign_in(client, SQUATTER) == 401
    assert next(m for m in smtp if str(m["To"]) == EMAIL)["Subject"]  # the squatter's link was sent, and is now dead


def test_an_oauth_email_the_provider_did_not_verify_does_not_displace_anything(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    sign_up(client, SQUATTER)
    location = callback(client, "microsoft", {"userinfo": {"tid": "t-1", "oid": "o-1", "email": EMAIL}})
    assert location == f"{FRONTEND}#error=account_mismatch"
    (account,) = accounts(three_users)
    assert account.oauth_provider is None


def test_an_oauth_account_counts_as_verified(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    callback(client, "google", {"userinfo": {"sub": "g-9", "email": EMAIL, "email_verified": True}})
    (account,) = accounts(three_users)
    assert account.email_verified is True
