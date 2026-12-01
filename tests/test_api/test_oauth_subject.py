"""OAuth accounts are keyed on the provider's subject id, never on the email alone (nOAuth)."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from vtt_server.routes.oauth import (
    OAuthIdentity,
    identity_from_github,
    identity_from_google,
    identity_from_microsoft,
)

TENANT = "11111111-1111-1111-1111-111111111111"
OBJECT = "22222222-2222-2222-2222-222222222222"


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
    assert identity_from_google(token) == OAuthIdentity("g-100", "a@example.com", True)


def test_google_without_a_sub_has_no_identity() -> None:
    assert identity_from_google({"userinfo": {"email": "a@example.com", "email_verified": True}}) is None


def test_google_unverified_email_is_dropped_but_the_subject_stays() -> None:
    identity = identity_from_google({"userinfo": {"sub": "g-100", "email": "a@example.com", "email_verified": False}})
    assert identity == OAuthIdentity("g-100", None, True)


@pytest.mark.asyncio
async def test_github_subject_is_the_numeric_user_id() -> None:
    client = github_client({"id": 4242, "login": "x", "email": "a@example.com"})
    assert await identity_from_github(client, {"access_token": "t"}) == OAuthIdentity("4242", "a@example.com", True)


@pytest.mark.asyncio
async def test_github_private_email_comes_from_the_verified_primary() -> None:
    emails = [{"email": "p@example.com", "primary": True, "verified": True}]
    client = github_client({"id": 4242}, emails)
    assert await identity_from_github(client, {"access_token": "t"}) == OAuthIdentity("4242", "p@example.com", True)


@pytest.mark.asyncio
async def test_github_without_an_id_has_no_identity() -> None:
    assert await identity_from_github(github_client({"login": "x", "email": "a@example.com"}), {"access_token": "t"}) is None


def test_microsoft_subject_joins_tenant_and_object_id() -> None:
    token = {"userinfo": {"oid": OBJECT, "tid": TENANT, "email": "a@example.com"}}
    assert identity_from_microsoft(token) == OAuthIdentity(f"{TENANT}:{OBJECT}", "a@example.com", False)


@pytest.mark.parametrize("claims", [{"oid": OBJECT}, {"tid": TENANT}, {}], ids=["no tid", "no oid", "neither"])
def test_microsoft_needs_both_oid_and_tid(claims: dict[str, str]) -> None:
    assert identity_from_microsoft({"userinfo": {**claims, "email": "a@example.com"}}) is None
