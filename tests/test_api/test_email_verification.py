"""Password sign-up proves the email: a single-use, time-limited link, stored hashed; unverified accounts cannot sign in."""

import asyncio
import hashlib
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server.app import app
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
    assert r.status_code == 201
    assert r.json()["email_verified"] is False
    (message,) = confirmations(smtp)
    token = link_token(message)
    user = stored(three_users)
    assert user.email_verified is False
    assert user.verification_token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert token != user.verification_token_hash
    assert user.verification_expires_at is not None


def sign_in(client: TestClient, password: str = PASSWORD) -> Any:
    return client.post("/auth/token", data={"username": "carol@example.com", "password": password})


def test_an_unverified_account_cannot_sign_in_and_is_told_to_check_its_email(client: TestClient, smtp: list[Any]) -> None:  # noqa: ARG001
    client.post("/auth/register", json=NEW)
    r = sign_in(client)
    assert r.status_code == 403
    assert r.json()["detail"] == "Check your email: confirm your address with the link we sent before signing in."


def test_a_wrong_password_on_an_unverified_account_is_still_a_plain_401(client: TestClient, smtp: list[Any]) -> None:  # noqa: ARG001
    client.post("/auth/register", json=NEW)
    assert sign_in(client, "not-the-password").status_code == 401
