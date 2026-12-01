"""Job submission is limited per account and per client address, however the request ends."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_api.conftest import PASSWORD
from vtt_server.access import job_address_limiter, job_user_limiter
from vtt_server.app import app
from vtt_server.routes.oauth import oauth_limiter

SUBMISSIONS = [
    ("/api/transcribe", {"engine": "openai"}),  # no key anywhere, so each one is refused with 422 once it passes the limit
    ("/api/diarize", {"num_speakers": "99"}),  # an impossible speaker count: 422 as well
]
# Routes that call a paid API with an upload or transcript but queue no job: same budget. Without a file or form they are 422.
CALLS = ["/api/detect-language", "/api/translate"]


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> Iterator[TestClient]:  # noqa: ARG001
    for limiter in (job_user_limiter, job_address_limiter):
        limiter.hits.clear()
    yield TestClient(app)
    for limiter in (job_user_limiter, job_address_limiter):
        limiter.hits.clear()


def login(client: TestClient, username: str) -> dict[str, str]:
    token = client.post("/auth/token", data={"username": username, "password": PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def submit(client: TestClient, headers: dict[str, str], path: str, data: dict[str, str]) -> int:
    return client.post(path, headers=headers, files={"file": ("a.mp3", b"x", "audio/mpeg")}, data=data).status_code


@pytest.mark.parametrize(("path", "data"), SUBMISSIONS)
def test_an_account_can_only_submit_so_many_jobs_per_window(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, path: str, data: dict[str, str]
) -> None:
    monkeypatch.setenv("VTT_JOB_RATE_LIMIT", "2")
    monkeypatch.setenv("VTT_JOB_ADDRESS_RATE_LIMIT", "0")
    alice = login(client, "alice")
    assert [submit(client, alice, path, data) for _ in range(3)] == [422, 422, 429]
    assert submit(client, login(client, "bob"), path, data) == 422  # another account is not affected


def test_one_address_has_a_budget_shared_by_its_accounts(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_JOB_RATE_LIMIT", "0")
    monkeypatch.setenv("VTT_JOB_ADDRESS_RATE_LIMIT", "2")
    path, data = SUBMISSIONS[0]
    alice, bob = login(client, "alice"), login(client, "bob")
    assert [submit(client, alice, path, data), submit(client, bob, path, data)] == [422, 422]
    assert submit(client, alice, path, data) == 429


def test_a_refusal_says_when_to_retry(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_JOB_RATE_LIMIT", "1")
    path, data = SUBMISSIONS[0]
    alice = login(client, "alice")
    submit(client, alice, path, data)
    refused = client.post(path, headers=alice, files={"file": ("a.mp3", b"x", "audio/mpeg")}, data=data)
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) > 0


def test_the_limits_can_be_switched_off(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_JOB_RATE_LIMIT", "0")
    monkeypatch.setenv("VTT_JOB_ADDRESS_RATE_LIMIT", "0")
    path, data = SUBMISSIONS[0]
    alice = login(client, "alice")
    assert {submit(client, alice, path, data) for _ in range(5)} == {422}


@pytest.mark.parametrize("path", CALLS)
def test_detect_language_and_translate_share_the_job_budget(client: TestClient, monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    monkeypatch.setenv("VTT_JOB_RATE_LIMIT", "2")
    monkeypatch.setenv("VTT_JOB_ADDRESS_RATE_LIMIT", "0")
    alice = login(client, "alice")
    assert [client.post(path, headers=alice).status_code for _ in range(3)] == [422, 422, 429]
    assert client.post(path, headers=login(client, "bob")).status_code == 422


def test_oauth_sign_in_is_limited_per_address(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_OAUTH_RATE_LIMIT", "2")
    oauth_limiter.hits.clear()
    codes = [client.get("/oauth/login/nowhere").status_code for _ in range(3)]
    assert codes == [400, 400, 429]
    assert client.get("/oauth/callback/nowhere").status_code == 429  # login and callback share the address budget
    oauth_limiter.hits.clear()
