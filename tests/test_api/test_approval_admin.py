"""Administrators review registration requests: list them with a count, and approve, reject or block each one."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD, confirm_email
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
    confirm_email(client, smtp, "carol@example.com")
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


def test_rejecting_removes_the_request_and_sends_a_short_notice(client: TestClient, smtp: list[Any]) -> None:
    carol = request_account(client, "carol@example.com")
    admin = bearer(client, "admin@example.com")
    assert client.post(f"/admin/requests/{carol}/reject", headers=admin).status_code == 204
    assert client.get("/admin/requests", headers=admin).json()["count"] == 0
    refused = client.post("/auth/token", data={"username": "carol@example.com", "password": PASSWORD})
    assert refused.status_code == 401  # the account is gone
    assert ("carol@example.com", "Your VTT Transcribe account request") in [(to(m), m["Subject"]) for m in smtp]
    request_account(client, "carol@example.com")  # a rejected person may ask again


def test_blocking_removes_the_request_and_refuses_the_email_again(client: TestClient, smtp: list[Any]) -> None:
    carol = request_account(client, "carol@example.com")
    assert client.post(f"/admin/requests/{carol}/block", headers=bearer(client, "admin@example.com")).status_code == 204
    assert ("carol@example.com", "Your VTT Transcribe account request") in [(to(m), m["Subject"]) for m in smtp]
    again = client.post("/auth/register", json={"email": " Carol@Example.COM", "password": PASSWORD})
    assert again.status_code == 403
    assert again.json() == {"detail": "This email cannot register here."}


def test_only_pending_accounts_can_be_rejected_or_blocked(client: TestClient) -> None:
    admin = bearer(client, "admin@example.com")
    assert client.post("/admin/requests/2/reject", headers=admin).status_code == 404
    assert client.post("/admin/requests/2/block", headers=admin).status_code == 404
    assert client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD}).status_code == 200


def test_a_new_request_emails_every_active_administrator(client: TestClient, smtp: list[Any]) -> None:
    admin = bearer(client, "admin@example.com")
    assert client.post("/admin/users/3/make-admin", headers=admin).status_code == 200  # bob
    request_account(client, "carol@example.com")
    confirm_email(client, smtp, "carol@example.com")
    notices = [m for m in smtp if m["Subject"] == "New VTT Transcribe account request"]
    assert sorted(to(m) for m in notices) == ["admin@example.com", "bob@example.com"]
    assert "carol@example.com" in notices[0].get_body(("plain",)).get_content()


def test_the_person_signing_up_is_told_their_request_is_waiting(client: TestClient, smtp: list[Any]) -> None:
    request_account(client, "carol@example.com")
    confirm_email(client, smtp, "carol@example.com")
    waiting = [m for m in smtp if to(m) == "carol@example.com" and "waiting" in m["Subject"]]
    assert [m["Subject"] for m in waiting] == ["Your VTT Transcribe account request is waiting"]


def test_making_a_pending_account_an_administrator_approves_it(client: TestClient) -> None:
    carol = request_account(client, "carol@example.com")
    admin = bearer(client, "admin@example.com")
    assert client.post(f"/admin/users/{carol}/make-admin", headers=admin).json()["approval"] == "approved"
    assert client.get("/admin/requests", headers=admin).json()["count"] == 0
