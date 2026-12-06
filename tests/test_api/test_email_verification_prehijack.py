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
    assert client.post("/auth/verify-email", json={"token": token, "password": OWNER_PASSWORD}).status_code == 200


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


def stored_hash(maker: async_sessionmaker[AsyncSession], email: str = VICTIM) -> tuple[int, str]:
    import asyncio

    from sqlalchemy import select

    from vtt_server.models import User

    async def read() -> tuple[int, str]:
        async with maker() as db:
            user = (await db.execute(select(User).where(User.email == email))).scalar_one()
            return user.id, user.hashed_password

    return asyncio.run(read())


def test_sign_up_never_stores_the_password_it_was_given(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    from vtt_server.auth import verify_password

    client.post("/auth/register", json={"email": VICTIM, "password": ATTACKER_PASSWORD})
    assert not verify_password(ATTACKER_PASSWORD, stored_hash(three_users)[1])


def test_sign_up_needs_only_an_address_when_the_link_will_set_the_password(client: TestClient, smtp: list[Any]) -> None:
    assert client.post("/auth/register", json={"email": VICTIM}).status_code == 202
    done = client.post("/auth/verify-email", json={"token": link_token(smtp), "password": OWNER_PASSWORD})
    assert done.status_code == 200
    assert sign_in(client, OWNER_PASSWORD) == 200


def test_sign_up_answers_the_same_for_a_new_an_unconfirmed_and_a_confirmed_address(
    client: TestClient, smtp: list[Any]
) -> None:
    new = client.post("/auth/register", json={"email": VICTIM})
    again = client.post("/auth/register", json={"email": VICTIM})
    confirmed = client.post("/auth/register", json={"email": "alice@example.com"})  # seeded, verified
    assert (new.status_code, again.status_code, confirmed.status_code) == (202, 202, 202)
    assert new.json() == again.json() == confirmed.json()
    assert [str(m["To"]) for m in smtp if m["Subject"] == mailer.CONFIRM_SUBJECT] == [VICTIM, VICTIM]  # none for alice


def test_signing_up_again_for_an_unconfirmed_address_keeps_the_account_and_sends_a_fresh_link(
    client: TestClient, smtp: list[Any], three_users: async_sessionmaker[AsyncSession]
) -> None:
    client.post("/auth/register", json={"email": VICTIM})
    first_id, first_hash = stored_hash(three_users)
    old = link_token(smtp)
    client.post("/auth/register", json={"email": VICTIM, "password": ATTACKER_PASSWORD})
    assert stored_hash(three_users) == (first_id, first_hash)
    new = link_token(smtp)
    assert new != old
    assert client.post("/auth/verify-email", json={"token": old, "password": OWNER_PASSWORD}).status_code == 400
    assert client.post("/auth/verify-email", json={"token": new, "password": OWNER_PASSWORD}).status_code == 200
    assert sign_in(client, ATTACKER_PASSWORD) == 401


def test_signing_up_for_a_confirmed_address_changes_nothing(client: TestClient) -> None:
    client.post("/auth/register", json={"email": "alice@example.com", "password": ATTACKER_PASSWORD})
    assert sign_in(client, PASSWORD, "alice@example.com") == 200
    assert sign_in(client, ATTACKER_PASSWORD, "alice@example.com") == 401


def test_repeated_sign_ups_for_one_address_are_rate_limited(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from vtt_server.routes.auth import resend_limiter

    monkeypatch.setenv("VTT_VERIFY_RESEND_LIMIT", "2")
    resend_limiter.reset(VICTIM)
    # the first sign-up creates the account; each later one for it counts as a resend
    assert [client.post("/auth/register", json={"email": VICTIM}).status_code for _ in range(4)] == [202, 202, 202, 429]
    resend_limiter.reset(VICTIM)


def test_the_sign_in_page_is_told_when_the_link_will_set_the_password(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client.get("/oauth/providers").json()["email_verification"] is True
    monkeypatch.delenv("SMTP_HOST")
    assert client.get("/oauth/providers").json()["email_verification"] is False


def test_the_confirmation_message_says_the_link_is_where_you_choose_a_password() -> None:
    _subject, text, html = mailer.verification_message("tok")
    assert "choose your password" in text
    assert "choose your password" in html
