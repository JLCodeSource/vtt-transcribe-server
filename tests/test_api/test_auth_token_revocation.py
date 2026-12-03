"""A token stops working when its account's password changes, however the password changed."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server.app import app

NEW_PASSWORD = "a-brand-new-pass"


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def login(client: TestClient, name: str, password: str = PASSWORD) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": f"{name}@example.com", "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_change_password_ends_every_older_session_and_returns_a_fresh_token(client: TestClient) -> None:
    stolen = login(client, "alice")
    mine = login(client, "alice")
    r = client.post("/auth/change-password", json={"current_password": PASSWORD, "new_password": NEW_PASSWORD}, headers=mine)
    assert r.status_code == 200
    assert r.json()["token_type"] == "bearer"
    fresh = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get("/auth/me", headers=stolen).status_code == 401
    assert client.get("/auth/me", headers=mine).status_code == 401
    assert client.get("/auth/me", headers=fresh).status_code == 200


def test_change_password_leaves_other_users_alone(client: TestClient) -> None:
    bob = login(client, "bob")
    alice = login(client, "alice")
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    assert client.post("/auth/change-password", json=body, headers=alice).status_code == 200
    assert client.get("/auth/me", headers=bob).status_code == 200


def test_admin_reset_ends_the_users_sessions(client: TestClient) -> None:
    alice = login(client, "alice")
    admin = login(client, "admin")
    assert client.post("/admin/users/2/reset-password", headers=admin).status_code == 200
    assert client.get("/auth/me", headers=alice).status_code == 401
    assert client.get("/auth/me", headers=admin).status_code == 200  # the administrator's own session is untouched


def test_a_token_survives_signing_in_again(client: TestClient) -> None:
    first = login(client, "alice")
    login(client, "alice")
    assert client.get("/auth/me", headers=first).status_code == 200
