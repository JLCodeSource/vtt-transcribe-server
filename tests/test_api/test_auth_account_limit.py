"""Sign-in is limited per account as well as per client address, so a spread-out guessing run is stopped too."""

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


def attempt(client: TestClient, name: str, password: str) -> int:
    return client.post("/auth/token", data={"username": f"{name}@example.com", "password": password}).status_code


def test_an_account_is_locked_after_repeated_failures_even_for_the_right_password(client: TestClient) -> None:
    assert [attempt(client, "alice", "wrong-password") for _ in range(3)] == [401, 401, 401]
    locked = client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD})
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) > 0


def test_other_accounts_are_not_affected(client: TestClient) -> None:
    for _ in range(3):
        attempt(client, "alice", "wrong-password")
    assert attempt(client, "bob", PASSWORD) == 200


def test_unknown_usernames_are_limited_the_same_way(client: TestClient) -> None:
    assert [attempt(client, "nobody", "wrong-password") for _ in range(4)] == [401, 401, 401, 429]


def test_a_successful_sign_in_clears_the_count(client: TestClient) -> None:
    for _ in range(2):
        attempt(client, "alice", "wrong-password")
    assert attempt(client, "alice", PASSWORD) == 200
    assert [attempt(client, "alice", "wrong-password") for _ in range(2)] == [401, 401]
    assert attempt(client, "alice", PASSWORD) == 200


def test_the_limit_can_be_switched_off(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_LOGIN_ACCOUNT_RATE_LIMIT", "0")
    assert [attempt(client, "alice", "wrong-password") for _ in range(6)] == [401] * 6
