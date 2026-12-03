"""Routes that check the current password (change-password, delete account) are limited per account too.

A stolen token must not become an unlimited password-guessing oracle.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server.app import app
from vtt_server.routes.auth import account_limiter


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:  # noqa: ARG001
    monkeypatch.setenv("VTT_LOGIN_ACCOUNT_RATE_LIMIT", "3")
    account_limiter.hits.clear()
    yield TestClient(app)
    account_limiter.hits.clear()


def login(client: TestClient, name: str = "alice") -> dict[str, str]:
    r = client.post("/auth/token", data={"username": f"{name}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def change(client: TestClient, headers: dict[str, str], current: str) -> int:
    body = {"current_password": current, "new_password": "a-brand-new-pass"}
    return client.post("/auth/change-password", json=body, headers=headers).status_code


def test_change_password_stops_accepting_guesses(client: TestClient) -> None:
    headers = login(client)
    assert [change(client, headers, "wrong-password") for _ in range(3)] == [400, 400, 400]
    assert change(client, headers, PASSWORD) == 429  # even the right one waits


def test_account_deletion_stops_accepting_guesses(client: TestClient) -> None:
    headers = login(client)
    guess = {"password": "wrong-password"}
    assert [client.request("DELETE", "/api/profile", json=guess, headers=headers).status_code for _ in range(3)] == [400] * 3
    assert client.request("DELETE", "/api/profile", json={"password": PASSWORD}, headers=headers).status_code == 429


def test_guesses_through_the_sign_in_form_and_change_password_share_one_budget(client: TestClient) -> None:
    headers = login(client)
    for _ in range(2):
        client.post("/auth/token", data={"username": "alice@example.com", "password": "wrong-password"})
    assert change(client, headers, "wrong-password") == 400  # the third failure
    assert client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD}).status_code == 429


def test_a_correct_current_password_clears_the_count(client: TestClient) -> None:
    headers = login(client, "bob")
    for _ in range(2):
        assert change(client, headers, "wrong-password") == 400
    assert change(client, headers, PASSWORD) == 200
