"""OAuth accounts are keyed on the provider's subject id, never on the email alone (nOAuth)."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server.app import app
from vtt_server.models import User
from vtt_server.routes import oauth as oauth_routes
from vtt_server.routes.oauth import (
    OAuthIdentity,
    identity_from_github,
    identity_from_google,
    identity_from_microsoft,
)

TENANT = "11111111-1111-1111-1111-111111111111"
OBJECT = "22222222-2222-2222-2222-222222222222"


def fields(identity: OAuthIdentity | None) -> tuple[str, str | None, bool] | None:
    """The identity as plain values (other tests reload the module, so its class is not always the imported one)."""
    return None if identity is None else (identity.subject, identity.email, identity.email_trusted)


def api_response(body: Any) -> MagicMock:
    reply = MagicMock()
    reply.status_code = 200
    reply.json.return_value = body
    return reply


def github_client(*bodies: Any) -> MagicMock:
    client = MagicMock()
    client.get = AsyncMock(side_effect=[api_response(b) for b in bodies])
    return client


# ---- each provider's subject is parsed correctly ---------------------------------------------------------------


def test_google_subject_is_the_sub_claim() -> None:
    token = {"userinfo": {"sub": "g-100", "email": "a@example.com", "email_verified": True}}
    assert fields(identity_from_google(token)) == ("g-100", "a@example.com", True)


def test_google_without_a_sub_has_no_identity() -> None:
    assert identity_from_google({"userinfo": {"email": "a@example.com", "email_verified": True}}) is None


def test_google_unverified_email_is_dropped_but_the_subject_stays() -> None:
    identity = identity_from_google({"userinfo": {"sub": "g-100", "email": "a@example.com", "email_verified": False}})
    assert fields(identity) == ("g-100", None, True)


@pytest.mark.asyncio
async def test_github_subject_is_the_numeric_user_id() -> None:
    client = github_client({"id": 4242, "login": "x", "email": "a@example.com"})
    assert fields(await identity_from_github(client, {"access_token": "t"})) == ("4242", "a@example.com", True)


@pytest.mark.asyncio
async def test_github_private_email_comes_from_the_verified_primary() -> None:
    emails = [{"email": "p@example.com", "primary": True, "verified": True}]
    client = github_client({"id": 4242}, emails)
    assert fields(await identity_from_github(client, {"access_token": "t"})) == ("4242", "p@example.com", True)


@pytest.mark.asyncio
async def test_github_without_an_id_has_no_identity() -> None:
    assert await identity_from_github(github_client({"login": "x", "email": "a@example.com"}), {"access_token": "t"}) is None


def test_microsoft_subject_joins_tenant_and_object_id() -> None:
    token = {"userinfo": {"oid": OBJECT, "tid": TENANT, "email": "a@example.com"}}
    assert fields(identity_from_microsoft(token)) == (f"{TENANT}:{OBJECT}", "a@example.com", False)


@pytest.mark.parametrize("claims", [{"oid": OBJECT}, {"tid": TENANT}, {}], ids=["no tid", "no oid", "neither"])
def test_microsoft_needs_both_oid_and_tid(claims: dict[str, str]) -> None:
    assert identity_from_microsoft({"userinfo": {**claims, "email": "a@example.com"}}) is None


# ---- sign-in matches on provider + subject ---------------------------------------------------------------------

FRONTEND = "http://localhost:3000"


@pytest.fixture(autouse=True)
def _frontend(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GOOGLE", "GITHUB", "MICROSOFT"):
        monkeypatch.setenv(f"{name}_CLIENT_ID", "")
        monkeypatch.setenv(f"{name}_CLIENT_SECRET", "")
    monkeypatch.setattr(oauth_routes, "FRONTEND_URL", FRONTEND)


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def callback(client: TestClient, provider: str, token: dict[str, Any], github: list[Any] | None = None) -> str:
    """Run the callback with a provider that returns ``token``; the redirect location it answers with."""
    fake = MagicMock()
    fake.authorize_access_token = AsyncMock(return_value=token)
    fake.get = AsyncMock(side_effect=[api_response(b) for b in github or []])
    with patch.object(oauth_routes.oauth, "create_client", return_value=fake):
        response = client.get(f"/oauth/callback/{provider}", follow_redirects=False)
    assert response.status_code == 307
    return response.headers["location"]


def users(maker: async_sessionmaker[AsyncSession]) -> dict[str, User]:
    async def read() -> dict[str, User]:
        async with maker() as db:
            return {u.email.split("@")[0]: u for u in (await db.execute(select(User))).scalars()}

    return asyncio.run(read())


def make_oauth_user(maker: async_sessionmaker[AsyncSession], name: str, provider: str, subject: str | None) -> None:
    async def write() -> None:
        async with maker() as db:
            user = (await db.execute(select(User).where(User.email == f"{name}@example.com"))).scalar_one()
            user.oauth_provider, user.oauth_subject = provider, subject
            await db.commit()

    asyncio.run(write())


def google(sub: str, email: str, *, verified: bool = True) -> dict[str, Any]:
    return {"userinfo": {"sub": sub, "email": email, "email_verified": verified}}


def microsoft(tid: str, oid: str, email: str) -> dict[str, Any]:
    return {"userinfo": {"tid": tid, "oid": oid, "email": email}}


def test_a_new_account_stores_the_subject(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    assert "#token=" in callback(client, "google", google("g-9", "new@example.com"))
    created = next(u for u in users(three_users).values() if u.email == "new@example.com")
    assert (created.oauth_provider, created.oauth_subject) == ("google", "g-9")


def test_an_email_change_at_the_provider_keeps_the_same_account(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "google", "g-1")
    location = callback(client, "google", google("g-1", "alice.renamed@example.com"))
    assert "#token=" in location
    assert "email=alice%40example.com" in location
    assert len(users(three_users)) == 3


def test_a_tenant_setting_the_victims_email_does_not_sign_in_to_the_victims_account(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "microsoft", f"{TENANT}:{OBJECT}")
    other_tenant = "33333333-3333-3333-3333-333333333333"
    location = callback(
        client, "microsoft", microsoft(other_tenant, "44444444-4444-4444-4444-444444444444", "alice@example.com")
    )
    assert location == f"{FRONTEND}#error=account_mismatch"


def test_a_legacy_google_account_is_linked_on_a_verified_email_match(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "google", None)
    assert "email=alice%40example.com" in callback(client, "google", google("g-1", "alice@example.com"))
    assert users(three_users)["alice"].oauth_subject == "g-1"


def test_a_legacy_github_account_is_linked_on_a_verified_email_match(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "github", None)
    location = callback(client, "github", {"access_token": "t"}, [{"id": 77, "email": "alice@example.com"}])
    assert "email=alice%40example.com" in location
    assert users(three_users)["alice"].oauth_subject == "77"


def test_a_legacy_microsoft_account_is_never_linked_on_an_unverified_email(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "microsoft", None)
    location = callback(client, "microsoft", microsoft(TENANT, OBJECT, "alice@example.com"))
    assert location == f"{FRONTEND}#error=account_mismatch"
    assert users(three_users)["alice"].oauth_subject is None


def test_an_account_already_bound_to_a_subject_is_not_taken_over_by_another_subject_with_its_email(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "google", "g-1")
    assert callback(client, "google", google("g-2", "alice@example.com")) == f"{FRONTEND}#error=account_mismatch"
    assert users(three_users)["alice"].oauth_subject == "g-1"


def test_a_token_without_a_subject_signs_nobody_in(client: TestClient) -> None:
    assert callback(client, "google", {"userinfo": {"email": "a@example.com", "email_verified": True}}) == (
        f"{FRONTEND}#error=oauth_failed"
    )


def test_a_new_account_stores_the_providers_email_folded_to_lower_case(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    location = callback(client, "google", google("g-9", "New.Person@Example.COM"))
    assert "email=new.person%40example.com" in location
    assert "new.person" in users(three_users)


def test_a_legacy_account_is_linked_whatever_case_the_provider_uses(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "google", None)
    assert "email=alice%40example.com" in callback(client, "google", google("g-1", "ALICE@example.com"))
    assert users(three_users)["alice"].oauth_subject == "g-1"


def test_an_unverified_email_never_creates_an_account(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    location = callback(client, "microsoft", microsoft(TENANT, OBJECT, "carol@example.com"))
    assert location == f"{FRONTEND}#error=email_unverified"
    assert len(users(three_users)) == 3


def test_a_microsoft_account_already_bound_to_its_subject_still_signs_in(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "microsoft", f"{TENANT}:{OBJECT}")
    assert "#token=" in callback(client, "microsoft", microsoft(TENANT, OBJECT, "anything@example.com"))


def test_a_new_oauth_account_waits_for_approval(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    location = callback(client, "google", google("g-9", "new@example.com"))
    assert "#token=" in location  # signed in, so the UI can say it is waiting
    assert users(three_users)["new"].approval == "pending"


def test_linking_a_legacy_oauth_account_keeps_it_approved(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "google", None)
    callback(client, "google", google("g-1", "alice@example.com"))
    assert users(three_users)["alice"].approval == "approved"


def block(client: TestClient, maker: async_sessionmaker[AsyncSession], name: str) -> None:
    """Have the administrator block ``name``'s pending request."""
    token = client.post("/auth/token", data={"username": "admin@example.com", "password": PASSWORD}).json()["access_token"]
    user_id = users(maker)[name].id
    r = client.post(f"/admin/requests/{user_id}/block", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 204, r.text


def test_a_blocked_oauth_subject_cannot_sign_up_again_even_with_a_new_email(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    callback(client, "google", google("g-9", "new@example.com"))
    block(client, three_users, "new")
    assert callback(client, "google", google("g-9", "other@example.com")) == f"{FRONTEND}#error=registration_blocked"
    assert "other" not in users(three_users)


def test_a_blocked_email_cannot_sign_up_again_through_another_subject_or_a_password(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    callback(client, "google", google("g-9", "new@example.com"))
    block(client, three_users, "new")
    assert callback(client, "google", google("g-10", "New@example.com")) == f"{FRONTEND}#error=registration_blocked"
    assert client.post("/auth/register", json={"email": "new@example.com", "password": PASSWORD}).status_code == 403
    assert "new" not in users(three_users)


def test_the_blocked_message_is_readable() -> None:
    assert "registration_blocked" in oauth_routes.ERROR_MESSAGES


def test_a_new_oauth_request_emails_the_administrators(client: TestClient, smtp: list[Any]) -> None:
    callback(client, "google", google("g-9", "new@example.com"))
    assert ("admin@example.com", "New VTT Transcribe account request") in [(m["To"], m["Subject"]) for m in smtp]


# ---- the unique index turns a race into a clean answer, not a server error --------------------------------------


def first_lookup_misses() -> Any:
    """Make the subject lookup miss once, as it does when another request links the same provider account meanwhile."""
    real = oauth_routes._user_by_subject
    calls = {"n": 0}

    async def lookup(db: AsyncSession, provider: str, subject: str) -> User | None:
        calls["n"] += 1
        return None if calls["n"] == 1 else await real(db, provider, subject)

    return patch.object(oauth_routes, "_user_by_subject", lookup)


def test_losing_a_sign_up_race_signs_in_to_the_account_that_won(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "google", "g-1")
    with first_lookup_misses():
        location = callback(client, "google", google("g-1", "other@example.com"))
    assert "#token=" in location
    assert "email=alice%40example.com" in location
    assert len(users(three_users)) == 3


def test_linking_a_legacy_account_to_a_provider_account_already_in_use_is_refused(
    client: TestClient, three_users: async_sessionmaker[AsyncSession]
) -> None:
    make_oauth_user(three_users, "alice", "google", "g-1")
    make_oauth_user(three_users, "bob", "google", None)
    with first_lookup_misses():
        location = callback(client, "google", google("g-1", "bob@example.com"))
    assert "#error=" in location
    assert "#token=" not in location
    assert users(three_users)["bob"].oauth_subject is None
