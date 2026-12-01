"""OAuth sign-in: the state check, verified emails only, one provider per account, no sign-in for disabled accounts."""

import asyncio
from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vtt_server.app import app
from vtt_server.models import User
from vtt_server.routes import oauth as oauth_routes

FRONTEND = "http://localhost:3000"


@pytest.fixture(autouse=True)
def _frontend(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GOOGLE", "GITHUB", "MICROSOFT"):
        monkeypatch.setenv(f"{name}_CLIENT_ID", "")
        monkeypatch.setenv(f"{name}_CLIENT_SECRET", "")
    monkeypatch.setattr(oauth_routes, "FRONTEND_URL", FRONTEND)


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


@pytest.fixture
def real_github() -> Iterator[None]:
    """A real authlib GitHub client (nothing is sent to GitHub: only the redirect and the state check run)."""
    oauth_routes.oauth.register(
        name="github",
        client_id="id",
        client_secret="secret",
        authorize_url="https://github.com/login/oauth/authorize",
        access_token_url="https://github.com/login/oauth/access_token",
        client_kwargs={"scope": "user:email"},
    )
    yield
    oauth_routes.oauth._registry.pop("github", None)
    oauth_routes.oauth._clients.pop("github", None)


def callback(client: TestClient, provider: str, token: dict[str, Any], github: list[Any] | None = None) -> str:
    """Run the callback with a provider that returns ``token``; the redirect location it answers with."""
    fake = MagicMock()
    fake.authorize_access_token = AsyncMock(return_value=token)
    fake.get = AsyncMock(side_effect=github or [])
    with patch.object(oauth_routes.oauth, "create_client", return_value=fake):
        response = client.get(f"/oauth/callback/{provider}", follow_redirects=False)
    assert response.status_code == 307
    return response.headers["location"]


def api_response(body: Any) -> MagicMock:
    reply = MagicMock()
    reply.status_code = 200
    reply.json.return_value = body
    return reply


def users(maker: async_sessionmaker[AsyncSession]) -> dict[str, User]:
    async def read() -> dict[str, User]:
        async with maker() as db:
            return {u.email: u for u in (await db.execute(select(User))).scalars()}

    return asyncio.run(read())


def make_oauth_user(maker: async_sessionmaker[AsyncSession], email: str, provider: str, *, active: bool = True) -> None:
    async def write() -> None:
        async with maker() as db:
            user = next(u for u in (await db.execute(select(User))).scalars() if u.email == email)
            user.oauth_provider, user.is_active = provider, active
            await db.commit()

    asyncio.run(write())


# ---- characterisation: the state check and the redirect target ---------------------------------------------------


def test_login_redirect_carries_a_random_state_and_the_callback_address(client: TestClient, real_github: None) -> None:  # noqa: ARG001
    first = client.get("/oauth/login/github", follow_redirects=False)
    second = TestClient(app).get("/oauth/login/github", follow_redirects=False)
    queries = [parse_qs(urlparse(r.headers["location"]).query) for r in (first, second)]
    assert len(queries[0]["state"][0]) >= 16
    assert queries[0]["state"] != queries[1]["state"]
    assert queries[0]["redirect_uri"] == ["http://testserver/oauth/callback/github"]
    assert "vtt_session" in first.cookies


def test_callback_with_a_forged_or_missing_state_signs_nobody_in(client: TestClient, real_github: None) -> None:  # noqa: ARG001
    for query in ("?code=abc&state=forged", "?code=abc", ""):
        location = client.get(f"/oauth/callback/github{query}", follow_redirects=False).headers["location"]
        assert location == f"{FRONTEND}#error=oauth_failed"
    client.get("/oauth/login/github", follow_redirects=False)  # a real state is now in this client's session
    location = client.get("/oauth/callback/github?code=abc&state=forged", follow_redirects=False).headers["location"]
    assert location == f"{FRONTEND}#error=oauth_failed"


def test_the_token_goes_to_the_configured_front_end_in_the_fragment(client: TestClient) -> None:
    location = callback(client, "google", {"userinfo": {"sub": "g-1", "email": "new@example.com", "email_verified": True}})
    assert location.startswith(f"{FRONTEND}#token=")
    assert "?" not in location  # fragment, never the query string (which servers and proxies log)


# ---- gaps ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("claims", [{"email_verified": False}, {}], ids=["unverified", "no claim"])
def test_google_email_must_be_verified(
    client: TestClient, three_users: async_sessionmaker[AsyncSession], claims: dict[str, Any]
) -> None:
    location = callback(client, "google", {"userinfo": {"sub": "g-1", "email": "victim@example.com", **claims}})
    assert location == f"{FRONTEND}#error=no_email"
    assert "victim@example.com" not in users(three_users)


def test_github_primary_email_must_be_verified(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    emails = [{"email": "victim@example.com", "primary": True, "verified": False}]
    location = callback(client, "github", {"access_token": "t"}, [api_response({"id": 1, "login": "x"}), api_response(emails)])
    assert location == f"{FRONTEND}#error=no_email"
    assert "victim@example.com" not in users(three_users)


def test_a_verified_google_email_still_creates_and_signs_in_an_account(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    location = callback(client, "google", {"userinfo": {"sub": "g-1", "email": "new@example.com", "email_verified": True}})
    assert "#token=" in location
    assert users(three_users)["new@example.com"].oauth_provider == "google"


def test_an_account_made_with_one_provider_cannot_be_entered_through_another(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice@example.com", "google")
    location = callback(client, "microsoft", {"userinfo": {"tid": "t-1", "oid": "o-1", "email": "alice@example.com"}})
    assert location == f"{FRONTEND}#error=account_mismatch"


def test_the_same_provider_still_signs_in(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    make_oauth_user(three_users, "alice@example.com", "google")
    location = callback(client, "google", {"userinfo": {"sub": "g-1", "email": "alice@example.com", "email_verified": True}})
    assert "#token=" in location


def test_a_deactivated_oauth_account_gets_no_token(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    make_oauth_user(three_users, "alice@example.com", "google", active=False)
    location = callback(client, "google", {"userinfo": {"sub": "g-1", "email": "alice@example.com", "email_verified": True}})
    assert location == f"{FRONTEND}#error=account_disabled"
