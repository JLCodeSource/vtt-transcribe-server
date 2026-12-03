"""Sign-up: the email is the login name, folded to lower case and unique in any case; passwords are bounded."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vtt_server.app import app

NEW = {"email": "carol@example.com", "password": "correct-horse-battery"}


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


@pytest.mark.parametrize("email", ["alice@example.com", "Alice@Example.COM", "  ALICE@example.com  "])
def test_an_email_already_registered_in_any_case_is_refused(client: TestClient, email: str) -> None:
    taken = client.post("/auth/register", json={**NEW, "email": email})
    assert taken.status_code == 400
    assert taken.json()["detail"] == "Email is already registered"


def test_a_new_account_signs_up_with_just_an_email_and_a_password(client: TestClient) -> None:
    r = client.post("/auth/register", json=NEW)
    assert r.status_code == 201
    assert r.json()["email"] == "carol@example.com"
    assert "username" not in r.json()
    assert client.post("/auth/token", data={"username": "carol@example.com", "password": NEW["password"]}).status_code == 200


def test_the_email_is_stored_folded_to_lower_case(client: TestClient) -> None:
    r = client.post("/auth/register", json={**NEW, "email": "  Carol.Smith@Example.COM "})
    assert r.status_code == 201
    assert r.json()["email"] == "carol.smith@example.com"


@pytest.mark.parametrize("password", ["", "short", "1234567"])
def test_sign_up_refuses_short_passwords(client: TestClient, password: str) -> None:
    assert client.post("/auth/register", json={**NEW, "password": password}).status_code == 422


def test_sign_up_refuses_passwords_bcrypt_would_silently_truncate(client: TestClient) -> None:
    assert client.post("/auth/register", json={**NEW, "password": "x" * 73}).status_code == 422
    assert client.post("/auth/register", json={**NEW, "password": "é" * 37}).status_code == 422  # 74 bytes
    assert client.post("/auth/register", json={**NEW, "password": "x" * 72}).status_code == 201
