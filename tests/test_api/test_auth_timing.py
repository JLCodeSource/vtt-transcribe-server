"""Signing in costs the same password check whether or not the account exists, so response time does not reveal it."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server import auth
from vtt_server.app import app
from vtt_server.models import User


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


@pytest.fixture
def hash_checks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The password hashes that sign-in compared a password against, in order."""
    seen: list[str] = []
    real = auth.verify_password

    def spy(plain: str, hashed: str) -> bool:
        seen.append(hashed)
        return real(plain, hashed)

    monkeypatch.setattr(auth, "verify_password", spy)
    return seen


def test_unknown_user_still_pays_for_a_password_check(client: TestClient, hash_checks: list[str]) -> None:
    assert client.post("/auth/token", data={"username": "nobody@example.com", "password": PASSWORD}).status_code == 401
    assert len(hash_checks) == 1


def test_oauth_account_still_pays_for_a_password_check(
    client: TestClient, three_users: async_sessionmaker[AsyncSession], hash_checks: list[str]
) -> None:
    async def make_oauth() -> None:
        async with three_users() as db:
            (await db.get(User, 2)).oauth_provider = "google"  # type: ignore[union-attr]
            await db.commit()

    asyncio.run(make_oauth())
    assert client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD}).status_code == 401
    assert len(hash_checks) == 1


def test_the_stand_in_check_never_succeeds(client: TestClient, hash_checks: list[str]) -> None:
    for password in (PASSWORD, "", "x" * 72):
        assert (
            client.post("/auth/token", data={"username": "nobody@example.com", "password": password or "-"}).status_code == 401
        )
    assert len(hash_checks) == 3


def test_real_accounts_still_sign_in(client: TestClient, hash_checks: list[str]) -> None:
    assert client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD}).status_code == 200
    assert len(hash_checks) == 1
