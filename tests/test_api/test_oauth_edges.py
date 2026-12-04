"""OAuth edge cases: provider replies that are malformed or fail, and an unexpected error while authorising."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import OpenDb
from vtt_server.app import app
from vtt_server.database import get_db
from vtt_server.routes import oauth


def _reply(status: int, body: Any) -> MagicMock:
    reply = MagicMock()
    reply.status_code = status
    reply.json.return_value = body
    return reply


def _github(*replies: Any) -> MagicMock:
    """A GitHub client whose successive ``get`` calls return (or raise) the given replies."""
    client = MagicMock()
    client.get = AsyncMock(side_effect=list(replies))
    return client


def _identity(client: MagicMock) -> oauth.OAuthIdentity | None:
    return asyncio.run(oauth.identity_from_github(client, {"access_token": "t"}))


def test_frontend_url_check_rejects_a_value_urlparse_cannot_read() -> None:
    assert oauth.validate_frontend_url(123) is False  # type: ignore[arg-type]


def test_google_token_without_userinfo_gives_no_identity() -> None:
    assert oauth.identity_from_google({"userinfo": "not a mapping"}) is None
    assert oauth.identity_from_google({}) is None


def test_github_user_api_http_error_gives_no_identity(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        assert _identity(_github(httpx.ConnectError("down"))) is None
    assert "HTTP error fetching GitHub user info" in caplog.text


def test_github_user_api_unexpected_failure_gives_no_identity(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        assert _identity(_github(ValueError("not json"))) is None
    assert "Unexpected error fetching GitHub user info" in caplog.text


def test_github_emails_api_error_status_leaves_the_email_unknown() -> None:
    identity = _identity(_github(_reply(200, {"id": 7, "email": None}), _reply(403, {})))
    assert identity is not None
    assert (identity.subject, identity.email) == ("7", None)


def test_github_emails_api_non_list_reply_leaves_the_email_unknown() -> None:
    identity = _identity(_github(_reply(200, {"id": 7, "email": None}), _reply(200, {"message": "odd"})))
    assert identity is not None
    assert identity.email is None


def test_github_ignores_an_email_that_is_not_text() -> None:
    identity = _identity(_github(_reply(200, {"id": 7, "email": 12345})))
    assert identity is not None
    assert identity.email is None


@pytest.fixture
def client(memory_db: OpenDb) -> Iterator[TestClient]:
    async def nothing(_db: AsyncSession) -> None:
        return None

    maker = memory_db(nothing)

    async def override() -> AsyncGenerator[AsyncSession, None]:
        async with maker() as db:
            yield db

    app.dependency_overrides[get_db] = override
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_callback_sends_the_person_back_when_authorisation_fails_unexpectedly(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    provider = MagicMock()
    provider.authorize_access_token = AsyncMock(side_effect=RuntimeError("provider unreachable"))
    monkeypatch.setattr(oauth.oauth, "create_client", lambda _name: provider)
    with caplog.at_level(logging.ERROR):
        response = client.get("/oauth/callback/google", follow_redirects=False)
    assert response.headers["location"].endswith("#error=oauth_failed")
    assert "Unexpected error during OAuth authorization for google" in caplog.text


def test_microsoft_is_listed_once_it_has_credentials(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICROSOFT_CLIENT_ID", "id")
    monkeypatch.setenv("MICROSOFT_CLIENT_SECRET", "secret")
    assert client.get("/oauth/providers").json() == {"providers": ["microsoft"]}


@pytest.fixture
def reload_oauth(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Re-run the module's import-time configuration under the current environment; restores the original afterwards."""
    import importlib

    yield lambda: importlib.reload(oauth)
    monkeypatch.undo()
    importlib.reload(oauth)


def test_microsoft_client_is_registered_when_it_has_credentials(reload_oauth: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MICROSOFT_CLIENT_ID", "id")
    monkeypatch.setenv("MICROSOFT_CLIENT_SECRET", "secret")
    module = reload_oauth()
    assert module.oauth.create_client("microsoft") is not None


def test_an_invalid_frontend_url_is_warned_about_at_start_up(
    reload_oauth: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("FRONTEND_URL", "not-a-url")
    with caplog.at_level(logging.WARNING):
        reload_oauth()
    assert "FRONTEND_URL 'not-a-url' is not a valid URL format" in caplog.text
