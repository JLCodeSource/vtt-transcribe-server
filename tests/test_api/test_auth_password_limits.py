"""Every way of setting a password refuses the ones bcrypt would silently truncate."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server.app import app


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def login(client: TestClient, name: str, password: str = PASSWORD) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": f"{name}@example.com", "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_change_password_refuses_more_than_72_bytes(client: TestClient) -> None:
    headers = login(client, "alice")
    body = {"current_password": PASSWORD, "new_password": "x" * 73}
    assert client.post("/auth/change-password", json=body, headers=headers).status_code == 400
    assert client.post("/auth/change-password", json={**body, "new_password": "x" * 72}, headers=headers).status_code == 200


def test_admin_reset_refuses_more_than_72_bytes(client: TestClient) -> None:
    admin = login(client, "admin")
    url = "/admin/users/2/reset-password"
    assert client.post(url, json={"temporary_password": "é" * 37}, headers=admin).status_code == 400
    assert client.post(url, json={"temporary_password": "x" * 72}, headers=admin).status_code == 200
    assert client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD}).status_code == 401
