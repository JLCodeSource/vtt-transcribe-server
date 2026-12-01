"""Sign-up: duplicate usernames and emails are indistinguishable, and passwords are bounded."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vtt_server.app import app

NEW = {"username": "carol", "email": "carol@example.com", "password": "correct-horse-battery"}


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def test_duplicate_username_and_duplicate_email_get_the_same_answer(client: TestClient) -> None:
    taken_username = client.post("/auth/register", json={**NEW, "username": "alice"})
    taken_email = client.post("/auth/register", json={**NEW, "email": "alice@example.com"})
    assert taken_username.status_code == taken_email.status_code == 400
    assert taken_username.json() == taken_email.json()
    assert "email" not in taken_email.json()["detail"].lower().replace("or email", "")


def test_a_new_account_can_still_sign_up_and_sign_in(client: TestClient) -> None:
    assert client.post("/auth/register", json=NEW).status_code == 201
    assert client.post("/auth/token", data={"username": "carol", "password": NEW["password"]}).status_code == 200


@pytest.mark.parametrize("password", ["", "short", "1234567"])
def test_sign_up_refuses_short_passwords(client: TestClient, password: str) -> None:
    assert client.post("/auth/register", json={**NEW, "password": password}).status_code == 422
    assert client.post("/auth/token", data={"username": "carol", "password": password}).status_code == 401  # no account


def test_sign_up_refuses_passwords_bcrypt_would_silently_truncate(client: TestClient) -> None:
    assert client.post("/auth/register", json={**NEW, "password": "x" * 73}).status_code == 422
    assert client.post("/auth/register", json={**NEW, "password": "é" * 37}).status_code == 422  # 74 bytes
    assert client.post("/auth/register", json={**NEW, "password": "x" * 72}).status_code == 201
