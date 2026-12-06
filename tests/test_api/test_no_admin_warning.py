"""A sign-up request with no active administrator to tell logs one warning that names the fix, and no address."""

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server.app import app
from vtt_server.models import User
from vtt_server.routes import oauth as oauth_routes

NEWCOMER = "newcomer@example.com"


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def remove_administrators(maker: async_sessionmaker[AsyncSession]) -> None:
    async def write() -> None:
        async with maker() as db:
            await db.execute(update(User).values(is_superuser=False))
            await db.commit()

    asyncio.run(write())


def sign_up_with_google(client: TestClient) -> None:
    token: dict[str, Any] = {"userinfo": {"sub": "g-77", "email": NEWCOMER, "email_verified": True}}
    fake = MagicMock()
    fake.authorize_access_token = AsyncMock(return_value=token)
    with patch.object(oauth_routes.oauth, "create_client", return_value=fake):
        assert client.get("/oauth/callback/google", follow_redirects=False).status_code == 307


def sign_up_with_password(client: TestClient) -> None:
    assert client.post("/auth/register", json={"email": NEWCOMER, "password": PASSWORD}).status_code == 201


def warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno == logging.WARNING and "administrator" in r.getMessage()]


@pytest.mark.parametrize("sign_up", [sign_up_with_password, sign_up_with_google], ids=["password", "oauth"])
def test_a_request_with_no_active_administrator_logs_one_warning_naming_the_fix(
    client: TestClient,
    three_users: async_sessionmaker[AsyncSession],
    caplog: pytest.LogCaptureFixture,
    sign_up: Any,
) -> None:
    remove_administrators(three_users)
    caplog.set_level(logging.WARNING)

    sign_up(client)

    found = warnings(caplog)
    assert len(found) == 1
    assert "manage promote" in found[0].getMessage()
    assert NEWCOMER not in caplog.text
    assert "example.com" not in caplog.text


@pytest.mark.parametrize("sign_up", [sign_up_with_password, sign_up_with_google], ids=["password", "oauth"])
def test_a_request_with_an_administrator_logs_no_warning(
    client: TestClient, caplog: pytest.LogCaptureFixture, sign_up: Any
) -> None:
    caplog.set_level(logging.WARNING)

    sign_up(client)

    assert warnings(caplog) == []
