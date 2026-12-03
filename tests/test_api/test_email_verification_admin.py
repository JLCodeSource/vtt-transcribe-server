"""How verification and approval combine: the administrator sees who is verified, and approval needs a verified email."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD, confirm_email
from vtt_server.app import app

UNVERIFIED = "This account's email is not verified yet, so it cannot be approved."


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def admin_headers(client: TestClient) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": "admin@example.com", "password": PASSWORD})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def sign_up(client: TestClient, email: str = "carol@example.com") -> int:
    r = client.post("/auth/register", json={"email": email, "password": PASSWORD})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def test_the_admin_sees_whether_each_request_and_user_is_verified(client: TestClient, smtp: list[Any]) -> None:  # noqa: ARG001
    sign_up(client, "carol@example.com")
    sign_up(client, "dave@example.com")
    confirm_email(client, smtp, "dave@example.com")
    admin = admin_headers(client)
    requests = client.get("/admin/requests", headers=admin).json()["requests"]
    assert {r["email"]: r["email_verified"] for r in requests} == {"carol@example.com": False, "dave@example.com": True}
    users = client.get("/admin/users", headers=admin).json()["users"]
    assert {u["email"]: u["email_verified"] for u in users}["alice@example.com"] is True
    assert {u["email"]: u["email_verified"] for u in users}["carol@example.com"] is False


def test_an_unverified_account_cannot_be_approved(client: TestClient, smtp: list[Any]) -> None:  # noqa: ARG001
    carol = sign_up(client)
    r = client.post(f"/admin/requests/{carol}/approve", headers=admin_headers(client))
    assert r.status_code == 409
    assert r.json()["detail"] == UNVERIFIED


def test_making_an_unverified_account_an_administrator_is_refused_too(client: TestClient, smtp: list[Any]) -> None:  # noqa: ARG001
    carol = sign_up(client)
    assert client.post(f"/admin/users/{carol}/make-admin", headers=admin_headers(client)).status_code == 409


def test_a_verified_account_can_be_approved(client: TestClient, smtp: list[Any]) -> None:
    carol = sign_up(client)
    confirm_email(client, smtp, "carol@example.com")
    assert client.post(f"/admin/requests/{carol}/approve", headers=admin_headers(client)).status_code == 200


def test_an_unverified_request_can_still_be_rejected(client: TestClient, smtp: list[Any]) -> None:  # noqa: ARG001
    carol = sign_up(client)
    assert client.post(f"/admin/requests/{carol}/reject", headers=admin_headers(client)).status_code == 204
