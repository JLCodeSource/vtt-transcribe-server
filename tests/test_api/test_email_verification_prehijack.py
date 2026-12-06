"""Whoever confirms an address chooses its password: one an attacker picked at sign-up must not survive confirmation."""

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server import mailer
from vtt_server.app import app

VICTIM = "victim@example.com"
ATTACKER_PASSWORD = "attacker-chose-this-1"
OWNER_PASSWORD = "the-owner-chose-this-2"


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession], smtp: list[Any]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def link_token(sent: list[Any], email: str = VICTIM) -> str:
    """The token in the newest confirmation message sent to ``email``."""
    mine = [m for m in sent if str(m["To"]) == email and m["Subject"] == mailer.CONFIRM_SUBJECT]
    body = str(mine[-1].get_body(preferencelist=("plain",)).get_content())
    found = re.search(r"(?:#verify-email=|Confirmation code: )([\w-]+)", body)
    assert found, body
    return found.group(1)


def sign_in(client: TestClient, password: str, email: str = VICTIM) -> int:
    return int(client.post("/auth/token", data={"username": email, "password": password}).status_code)


def test_a_password_chosen_by_an_attacker_at_sign_up_does_not_survive_the_victims_confirmation(
    client: TestClient, smtp: list[Any]
) -> None:
    client.post("/auth/register", json={"email": VICTIM, "password": ATTACKER_PASSWORD})
    done = client.post("/auth/verify-email", json={"token": link_token(smtp), "password": OWNER_PASSWORD})
    assert done.status_code == 200
    assert sign_in(client, ATTACKER_PASSWORD) == 401
    assert sign_in(client, OWNER_PASSWORD) == 200


def test_confirming_needs_a_password(client: TestClient, smtp: list[Any]) -> None:
    client.post("/auth/register", json={"email": VICTIM, "password": ATTACKER_PASSWORD})
    token = link_token(smtp)
    assert client.post("/auth/verify-email", json={"token": token}).status_code == 422
    assert sign_in(client, ATTACKER_PASSWORD) == 403  # still unconfirmed: the link was not spent


def test_a_password_that_breaks_the_rules_does_not_spend_the_link(client: TestClient, smtp: list[Any]) -> None:
    client.post("/auth/register", json={"email": VICTIM, "password": ATTACKER_PASSWORD})
    token = link_token(smtp)
    assert client.post("/auth/verify-email", json={"token": token, "password": "short"}).status_code == 422
    assert client.post("/auth/verify-email", json={"token": token, "password": OWNER_PASSWORD}).status_code == 200


def test_a_person_signing_up_and_confirming_their_own_address_signs_in_with_the_password_they_chose(
    client: TestClient, smtp: list[Any]
) -> None:
    client.post("/auth/register", json={"email": VICTIM, "password": PASSWORD})
    client.post("/auth/verify-email", json={"token": link_token(smtp), "password": OWNER_PASSWORD})
    assert sign_in(client, OWNER_PASSWORD) == 200
