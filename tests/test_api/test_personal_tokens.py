"""Personal API tokens: made from a signed-in session, shown once, stored hashed, revocable, usable as a bearer token."""

import hashlib

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server.app import app
from vtt_server.models import PersonalAccessToken


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def sign_in(client: TestClient, email: str = "alice@example.com") -> dict[str, str]:
    r = client.post("/auth/token", data={"username": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def make_token(client: TestClient, email: str = "alice@example.com", name: str = "laptop") -> dict[str, str]:
    r = client.post("/api/tokens", json={"name": name}, headers=sign_in(client, email))
    assert r.status_code == 201, r.text
    return r.json()


def test_creating_a_token_returns_it_once(client: TestClient) -> None:
    made = make_token(client)
    assert made["token"].startswith("vtt_pat_")
    assert len(made["token"]) >= 40
    assert made["name"] == "laptop"


def test_listing_never_shows_the_token(client: TestClient) -> None:
    made = make_token(client)
    listed = client.get("/api/tokens", headers=sign_in(client)).json()
    assert [t["name"] for t in listed] == ["laptop"]
    assert "token" not in listed[0]
    assert made["token"] not in str(listed)
    assert made["token"].startswith(listed[0]["prefix"])


def test_only_a_hash_of_the_token_is_stored(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    import asyncio

    made = make_token(client)

    async def rows() -> list[PersonalAccessToken]:
        async with three_users() as db:
            return list((await db.execute(select(PersonalAccessToken))).scalars())

    (row,) = asyncio.run(rows())
    assert row.token_hash == hashlib.sha256(made["token"].encode()).hexdigest()
    assert made["token"] not in {row.token_hash, row.prefix}


def test_users_only_see_and_revoke_their_own_tokens(client: TestClient) -> None:
    mine = make_token(client, "alice@example.com")
    make_token(client, "bob@example.com", name="bobs")
    assert [t["name"] for t in client.get("/api/tokens", headers=sign_in(client)).json()] == ["laptop"]
    assert client.delete(f"/api/tokens/{mine['id'] + 1}", headers=sign_in(client)).status_code == 404
    assert client.delete(f"/api/tokens/{mine['id']}", headers=sign_in(client)).status_code == 204
    assert client.get("/api/tokens", headers=sign_in(client)).json() == []


def test_signed_out_callers_cannot_list_or_make_tokens(client: TestClient) -> None:
    assert client.get("/api/tokens").status_code == 401
    assert client.post("/api/tokens", json={"name": "x"}).status_code == 401

