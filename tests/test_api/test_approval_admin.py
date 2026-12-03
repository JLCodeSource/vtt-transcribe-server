"""Administrators review registration requests: list them with a count, and approve, reject or block each one."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server.app import app


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def bearer(client: TestClient, email: str) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def request_account(client: TestClient, email: str) -> int:
    """Sign up as ``email``; the new account's id."""
    r = client.post("/auth/register", json={"email": email, "password": PASSWORD})
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def to(message: Any) -> str:
    return str(message["To"])


def test_only_administrators_see_requests(client: TestClient) -> None:
    assert client.get("/admin/requests").status_code == 401
    assert client.get("/admin/requests", headers=bearer(client, "alice@example.com")).status_code == 403


def test_pending_requests_are_listed_oldest_first_with_a_count(client: TestClient) -> None:
    request_account(client, "carol@example.com")
    request_account(client, "dave@example.com")
    body = client.get("/admin/requests", headers=bearer(client, "admin@example.com")).json()
    assert body["count"] == 2
    assert [(r["email"], r["provider"]) for r in body["requests"]] == [
        ("carol@example.com", "password"),
        ("dave@example.com", "password"),
    ]
    assert all(r["requested_at"] for r in body["requests"])


def test_approving_lets_the_user_in_and_emails_them(client: TestClient, smtp: list[Any]) -> None:
    carol = request_account(client, "carol@example.com")
    admin = bearer(client, "admin@example.com")
    r = client.post(f"/admin/requests/{carol}/approve", headers=admin)
    assert r.status_code == 200
    assert r.json()["approval"] == "approved"
    assert client.get("/api/engines", headers=bearer(client, "carol@example.com")).status_code == 200
    assert client.get("/admin/requests", headers=admin).json()["count"] == 0
    assert ("carol@example.com", "Your VTT Transcribe account is ready") in [(to(m), m["Subject"]) for m in smtp]


def test_only_a_pending_account_can_be_approved(client: TestClient) -> None:
    admin = bearer(client, "admin@example.com")
    assert client.post("/admin/requests/2/approve", headers=admin).status_code == 404  # alice is already approved
    assert client.post("/admin/requests/999/approve", headers=admin).status_code == 404
