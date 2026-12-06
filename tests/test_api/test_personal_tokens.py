"""Personal API tokens: made from a signed-in session, shown once, stored hashed, revocable, usable as a bearer token."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server.app import app
from vtt_server.models import PersonalAccessToken, User


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def sign_in(client: TestClient, email: str = "alice@example.com") -> dict[str, str]:
    r = client.post("/auth/token", data={"username": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def stored_tokens(maker: async_sessionmaker[AsyncSession]) -> list[PersonalAccessToken]:
    async def rows() -> list[PersonalAccessToken]:
        async with maker() as db:
            return list((await db.execute(select(PersonalAccessToken))).scalars())

    return asyncio.run(rows())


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

    made = make_token(client)

    (row,) = stored_tokens(three_users)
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


def bearer(made: dict[str, str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {made['token']}"}


def update_row(maker: async_sessionmaker[AsyncSession], query: Select[Any], **fields: object) -> None:
    """Set fields on the one row the query finds, in its own session, as the app would not."""

    async def update() -> None:
        async with maker() as db:
            row = (await db.execute(query)).scalar_one()
            for name, value in fields.items():
                setattr(row, name, value)
            await db.commit()

    asyncio.run(update())


def set_user(maker: async_sessionmaker[AsyncSession], email: str, **fields: object) -> None:
    update_row(maker, select(User).where(User.email == email), **fields)


def test_a_token_signs_in_as_its_owner(client: TestClient) -> None:
    made = make_token(client)
    assert client.get("/auth/me", headers=bearer(made)).json()["email"] == "alice@example.com"
    assert client.get("/api/engines", headers=bearer(made)).status_code == 200


def test_a_token_only_ever_reaches_its_owners_jobs(client: TestClient) -> None:
    from vtt_server.routes.transcription import jobs

    jobs["bobs-job"] = {"job_id": "bobs-job", "user_id": 3, "status": "completed", "filename": "b.mp3"}
    made = make_token(client)
    assert client.get("/api/jobs/bobs-job", headers=bearer(made)).status_code == 404
    assert client.get("/api/jobs", headers=bearer(made)).json()["jobs"] == []


def test_using_a_token_records_when(client: TestClient) -> None:
    made = make_token(client)
    assert client.get("/api/tokens", headers=sign_in(client)).json()[0]["last_used_at"] is None
    client.get("/api/engines", headers=bearer(made))
    assert client.get("/api/tokens", headers=sign_in(client)).json()[0]["last_used_at"] is not None


def test_a_revoked_token_stops_working(client: TestClient) -> None:
    made = make_token(client)
    assert client.delete(f"/api/tokens/{made['id']}", headers=sign_in(client)).status_code == 204
    assert client.get("/api/engines", headers=bearer(made)).status_code == 401


@pytest.mark.parametrize("token", ["vtt_pat_", "vtt_pat_not-a-real-token", "vtt_pat_" + "a" * 43])
def test_an_unknown_token_is_refused(client: TestClient, token: str) -> None:
    r = client.get("/api/engines", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_a_pending_users_token_is_refused_by_the_same_gate(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    made = make_token(client)
    set_user(three_users, "alice@example.com", approval="pending")
    r = client.get("/api/engines", headers=bearer(made))
    assert (r.status_code, r.json()) == (403, {"detail": "Your account is waiting for an administrator's approval."})


def test_a_blocked_users_token_is_refused(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    made = make_token(client)
    set_user(three_users, "alice@example.com", is_active=False)
    assert client.get("/api/engines", headers=bearer(made)).status_code == 400


def test_a_token_cannot_make_more_tokens(client: TestClient) -> None:
    made = make_token(client)
    r = client.post("/api/tokens", json={"name": "child"}, headers=bearer(made))
    assert r.status_code == 403
    assert len(client.get("/api/tokens", headers=sign_in(client)).json()) == 1


def test_deleting_an_account_deletes_its_tokens(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    made = make_token(client)
    r = client.request("DELETE", "/api/profile", json={"password": PASSWORD}, headers=sign_in(client))
    assert r.status_code == 204, r.text

    assert stored_tokens(three_users) == []
    assert client.get("/api/engines", headers=bearer(made)).status_code == 401


def add_alices_job() -> None:
    from vtt_transcribe import speakers

    from vtt_server import versions
    from vtt_server.routes.transcription import jobs

    jobs["alices"] = {"job_id": "alices", "user_id": 2, "status": "completed", "filename": "a.mp3"}
    versions.set_original(jobs["alices"], speakers.parse_transcript("[00:00:00 - 00:00:05] Hello"))


def test_a_token_in_the_query_string_is_refused_whatever_its_kind_but_the_header_works(client: TestClient) -> None:
    add_alices_job()
    made = make_token(client)
    in_url = client.get("/api/jobs/alices/versions", params={"access_token": made["token"]})
    assert in_url.status_code == 401
    assert client.get("/api/jobs/alices/versions", headers=bearer(made)).status_code == 200
    jwt = sign_in(client)["Authorization"].split(" ", 1)[1]
    assert client.get("/api/jobs/alices/versions", params={"access_token": jwt}).status_code == 401  # login tokens too


def test_a_token_in_the_query_string_cannot_open_the_websocket(client: TestClient) -> None:
    from starlette.testclient import WebSocketDenialResponse

    add_alices_job()
    made = make_token(client)
    with (
        pytest.raises(WebSocketDenialResponse) as refused,
        client.websocket_connect(f"/ws/jobs/alices?access_token={made['token']}"),
    ):
        pass
    assert refused.value.status_code == 401


def days_until(expires_at: str | None) -> float:
    assert expires_at is not None
    moment = datetime.fromisoformat(expires_at)
    return (moment - datetime.now(UTC)).total_seconds() / 86400


def make_expiring(client: TestClient, body: dict[str, object]) -> dict[str, str]:
    return client.post("/api/tokens", json={"name": "laptop", **body}, headers=sign_in(client)).json()


def test_a_token_expires_after_90_days_unless_told_otherwise(client: TestClient) -> None:
    assert round(days_until(make_token(client)["expires_at"])) == 90


@pytest.mark.parametrize("days", [30, 365])
def test_a_token_expires_after_the_days_asked_for(client: TestClient, days: int) -> None:
    assert round(days_until(make_expiring(client, {"expires_in_days": days})["expires_at"])) == days


def test_a_token_can_be_made_to_never_expire(client: TestClient) -> None:
    made = make_expiring(client, {"expires_in_days": None})
    assert made["expires_at"] is None
    assert client.get("/api/tokens", headers=sign_in(client)).json()[0]["expires_at"] is None


@pytest.mark.parametrize("days", [0, -5, 3651])
def test_a_nonsense_expiry_is_refused(client: TestClient, days: int) -> None:
    r = client.post("/api/tokens", json={"name": "x", "expires_in_days": days}, headers=sign_in(client))
    assert r.status_code == 422
    assert client.get("/api/tokens", headers=sign_in(client)).json() == []


def set_token(maker: async_sessionmaker[AsyncSession], **fields: object) -> None:
    update_row(maker, select(PersonalAccessToken), **fields)


def test_an_expired_token_is_refused(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    made = make_token(client)
    assert client.get("/api/engines", headers=bearer(made)).status_code == 200
    set_token(three_users, expires_at=datetime.now(UTC) - timedelta(seconds=1))
    r = client.get("/api/engines", headers=bearer(made))
    assert r.status_code == 401
    assert r.headers["WWW-Authenticate"] == "Bearer"


def test_an_expired_token_is_not_marked_as_used_and_can_still_be_revoked(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    made = make_token(client)
    set_token(three_users, expires_at=datetime.now(UTC) - timedelta(days=1))
    client.get("/api/engines", headers=bearer(made))
    (row,) = client.get("/api/tokens", headers=sign_in(client)).json()
    assert row["last_used_at"] is None
    assert client.delete(f"/api/tokens/{made['id']}", headers=sign_in(client)).status_code == 204


def test_a_token_with_time_left_keeps_recording_use(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    made = make_token(client)
    set_token(three_users, expires_at=datetime.now(UTC) + timedelta(minutes=5))
    assert client.get("/api/engines", headers=bearer(made)).status_code == 200
    assert client.get("/api/tokens", headers=sign_in(client)).json()[0]["last_used_at"] is not None


def test_a_token_that_never_expires_keeps_working(client: TestClient) -> None:
    made = make_expiring(client, {"expires_in_days": None})
    assert client.get("/api/engines", headers=bearer(made)).status_code == 200
