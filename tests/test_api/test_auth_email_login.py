"""Sign-in: the OAuth2 password form's ``username`` field carries the email, in any letter case."""

from collections.abc import Iterator

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests import TEST_SECRET_KEY
from tests.test_api.conftest import PASSWORD
from vtt_server.app import app
from vtt_server.auth import ALGORITHM
from vtt_server.email_address import normalize_email
from vtt_server.routes.auth import account_limiter


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:  # noqa: ARG001
    monkeypatch.setenv("VTT_LOGIN_ACCOUNT_RATE_LIMIT", "3")
    account_limiter.hits.clear()
    yield TestClient(app)
    account_limiter.hits.clear()


def sign_in(client: TestClient, login: str, password: str = PASSWORD) -> int:
    return client.post("/auth/token", data={"username": login, "password": password}).status_code


@pytest.mark.parametrize(("raw", "folded"), [("Alice@Example.COM", "alice@example.com"), ("  bob@x.org\t", "bob@x.org")])
def test_normalize_email_trims_and_lower_cases(raw: str, folded: str) -> None:
    assert normalize_email(raw) == folded


@pytest.mark.parametrize("login", ["alice@example.com", "ALICE@example.com", " Alice@Example.Com "])
def test_sign_in_takes_the_email_in_any_case(client: TestClient, login: str) -> None:
    assert sign_in(client, login) == 200


def test_the_old_username_no_longer_signs_in(client: TestClient) -> None:
    assert sign_in(client, "alice") == 401


def test_a_wrong_password_names_the_email(client: TestClient) -> None:
    r = client.post("/auth/token", data={"username": "alice@example.com", "password": "wrong-password"})
    assert r.json()["detail"] == "Incorrect email or password"


def test_case_variants_share_one_guess_budget(client: TestClient) -> None:
    for login in ("alice@example.com", "ALICE@example.com", "Alice@Example.com"):
        assert sign_in(client, login, "wrong-password") == 401
    assert sign_in(client, "alice@EXAMPLE.com") == 429


def test_me_shows_the_email_and_no_username(client: TestClient) -> None:
    token = client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD}).json()["access_token"]
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["email"] == "alice@example.com"
    assert "username" not in me


def test_the_token_subject_is_the_account_id(client: TestClient) -> None:
    token = client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD}).json()["access_token"]
    assert jwt.decode(token, TEST_SECRET_KEY, algorithms=[ALGORITHM])["sub"] == "2"
