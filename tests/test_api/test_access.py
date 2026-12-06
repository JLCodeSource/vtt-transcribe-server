"""Access control with real tokens: login required, job ownership, capacity, rate limits, registration switch."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect

from tests.test_api.conftest import PASSWORD, bearer
from vtt_server.app import app
from vtt_server.routes.transcription import jobs


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def login(client: TestClient, name: str) -> dict[str, str]:
    return bearer(client, f"{name}@example.com")


def token_of(headers: dict[str, str]) -> str:
    return headers["Authorization"].split(" ", 1)[1]


def make_job(job_id: str, user_id: int | None, status: str = "completed") -> None:
    job = {
        "job_id": job_id,
        "status": status,
        "filename": "a.wav",
        "result": "[00:00:00 - 00:00:02] Hello",
        "segments": [{"start": 0, "end": 2, "text": "Hello", "speaker": "SPEAKER_00"}],
    }
    if user_id is not None:
        job["user_id"] = user_id
    jobs[job_id] = job


# ---- login required ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/engines"),
        ("post", "/api/transcribe"),
        ("post", "/api/diarize"),
        ("post", "/api/detect-language"),
        ("post", "/api/translate"),
        ("get", "/api/jobs/x"),
        ("delete", "/api/jobs/x"),
        ("get", "/api/jobs/x/download"),
        ("get", "/api/jobs/x/segments"),
        ("get", "/api/jobs/x/speakers"),
        ("post", "/api/jobs/x/translate"),
    ],
)
def test_api_requires_login(client: TestClient, method: str, path: str) -> None:
    assert getattr(client, method)(path).status_code == 401


def test_websocket_requires_login(client: TestClient) -> None:
    make_job("j1", 2)
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/jobs/j1"):
        pass


def test_user_who_must_change_password_is_blocked(client: TestClient) -> None:
    temporary = client.post("/admin/users/3/reset-password", headers=login(client, "admin")).json()["temporary_password"]
    token = client.post("/auth/token", data={"username": "bob@example.com", "password": temporary}).json()["access_token"]
    assert client.get("/api/engines", headers={"Authorization": f"Bearer {token}"}).status_code == 403


# ---- ownership ---------------------------------------------------------------------------------------------------


def test_owner_sees_job_others_get_404(client: TestClient) -> None:
    make_job("j1", 2)  # alice
    alice, bob, admin = login(client, "alice"), login(client, "bob"), login(client, "admin")
    assert client.get("/api/jobs/j1", headers=alice).status_code == 200
    assert client.get("/api/jobs/j1", headers=admin).status_code == 200
    assert client.get("/api/jobs/j1", headers=bob).status_code == 404
    assert client.get("/api/jobs/nope", headers=bob).status_code == 404  # indistinguishable from "not yours"


def test_job_status_hides_owner_id(client: TestClient) -> None:
    make_job("j1", 2)
    body = client.get("/api/jobs/j1", headers=login(client, "alice")).json()
    assert "user_id" not in body


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/jobs/j1/download"),
        ("get", "/api/jobs/j1/segments"),
        ("get", "/api/jobs/j1/speakers"),
        ("put", "/api/jobs/j1/speakers/SPEAKER_00"),
        ("post", "/api/jobs/j1/rediarize"),
        ("post", "/api/jobs/j1/translate"),
        ("delete", "/api/jobs/j1"),
    ],
)
def test_other_users_cannot_touch_a_job(client: TestClient, method: str, path: str) -> None:
    make_job("j1", 2)
    r = getattr(client, method)(path, headers=login(client, "bob"))
    assert r.status_code == 404
    assert "j1" in jobs  # nothing was deleted


def test_owner_can_delete_own_job(client: TestClient) -> None:
    make_job("j1", 2)
    assert client.delete("/api/jobs/j1", headers=login(client, "alice")).status_code == 204
    assert "j1" not in jobs


def test_job_without_owner_is_admin_only(client: TestClient) -> None:
    make_job("legacy", None)
    assert client.get("/api/jobs/legacy", headers=login(client, "alice")).status_code == 404
    assert client.get("/api/jobs/legacy", headers=login(client, "admin")).status_code == 200


@pytest.mark.parametrize(
    "path",
    ["/api/jobs/j1", "/api/jobs/j1/speakers", "/api/jobs/j1/segments", "/api/jobs/j1/download", "/api/engines", "/auth/me"],
)
def test_the_login_token_is_refused_in_the_query_string_everywhere(client: TestClient, path: str) -> None:
    """A URL is logged by proxies and kept in history: only the Authorization header carries the login token."""
    make_job("j1", 2)
    token = token_of(login(client, "alice"))
    assert client.get(path, params={"access_token": token}).status_code == 401
    assert client.get(path, params={"access_token": token, "token": token, "ticket": token}).status_code == 401
    assert client.get(path, headers=login(client, "alice")).status_code == 200


def test_websocket_owner_only(client: TestClient) -> None:
    make_job("j1", 2)
    alice, bob = login(client, "alice"), login(client, "bob")
    ticket = client.post("/api/jobs/j1/ticket", json={"purpose": "ws"}, headers=alice).json()["ticket"]
    with client.websocket_connect(f"/ws/jobs/j1?ticket={ticket}") as ws:
        assert ws.receive_json()["job_id"] == "j1"
    assert client.post("/api/jobs/j1/ticket", json={"purpose": "ws"}, headers=bob).status_code == 404
    ticket = client.post("/api/jobs/j1/ticket", json={"purpose": "ws"}, headers=alice).json()["ticket"]
    del jobs["j1"]  # gone between asking for the ticket and connecting
    with client.websocket_connect(f"/ws/jobs/j1?ticket={ticket}") as ws:
        assert ws.receive_json()["error"] == "Job not found"


# ---- capacity ----------------------------------------------------------------------------------------------------


def test_per_user_cap_and_job_owner(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_MAX_ACTIVE_JOBS_PER_USER", "1")
    monkeypatch.setenv("VTT_MAX_ACTIVE_JOBS", "0")
    make_job("running", 2, status="processing")
    files = {"file": ("a.mp3", b"x", "audio/mpeg")}
    alice, bob = login(client, "alice"), login(client, "bob")
    blocked = client.post("/api/diarize", files=files, headers=alice)
    assert blocked.status_code == 429
    ok = client.post("/api/diarize", files={"file": ("a.mp3", b"x", "audio/mpeg")}, headers=bob)
    assert ok.status_code == 200, ok.text
    assert jobs[ok.json()["job_id"]]["user_id"] == 3  # bob


def test_server_wide_cap_returns_503(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_MAX_ACTIVE_JOBS_PER_USER", "0")
    monkeypatch.setenv("VTT_MAX_ACTIVE_JOBS", "1")
    make_job("running", 3, status="pending")
    r = client.post("/api/diarize", files={"file": ("a.mp3", b"x", "audio/mpeg")}, headers=login(client, "alice"))
    assert r.status_code == 503
    assert r.headers["retry-after"] == "60"


def test_diarize_validates_file_type_and_size(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    h = login(client, "alice")
    bad_type = client.post("/api/diarize", files={"file": ("a.exe", b"x", "application/octet-stream")}, headers=h)
    assert bad_type.status_code == 400
    monkeypatch.setattr("vtt_server.routes.transcription.MAX_FILE_SIZE", 5)
    too_big = client.post("/api/diarize", files={"file": ("a.mp3", b"123456", "audio/mpeg")}, headers=h)
    assert too_big.status_code == 413


# ---- rate limits and registration --------------------------------------------------------------------------------


def test_login_is_rate_limited(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from vtt_server.routes.auth import login_limiter

    login_limiter.hits.clear()
    monkeypatch.setenv("VTT_LOGIN_RATE_LIMIT", "3")
    codes = [
        client.post("/auth/token", data={"username": "alice@example.com", "password": "wrong"}).status_code for _ in range(5)
    ]
    assert codes == [401, 401, 401, 429, 429]
    assert (
        int(client.post("/auth/token", data={"username": "alice@example.com", "password": "wrong"}).headers["retry-after"]) > 0
    )
    login_limiter.hits.clear()


def test_registration_can_be_closed(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"email": "carol@example.com", "password": PASSWORD}
    monkeypatch.setenv("VTT_ALLOW_REGISTRATION", "false")
    r = client.post("/auth/register", json=body)
    assert r.status_code == 403
    assert r.json()["detail"] == "Registration is closed"
    monkeypatch.setenv("VTT_ALLOW_REGISTRATION", "true")
    assert client.post("/auth/register", json=body).status_code == 201


def test_rate_limiter_window_expires() -> None:
    from types import SimpleNamespace

    from fastapi import HTTPException

    from vtt_server.access import RateLimiter

    limiter = RateLimiter("VTT_TEST_LIMIT_UNSET", 2, 1)
    request = SimpleNamespace(client=SimpleNamespace(host="1.2.3.4"))
    limiter(request)  # type: ignore[arg-type]
    limiter(request)  # type: ignore[arg-type]
    with pytest.raises(HTTPException) as exc:
        limiter(request)  # type: ignore[arg-type]
    assert exc.value.status_code == 429
    limiter.hits["1.2.3.4"][0] -= 5  # age both hits past the window
    limiter.hits["1.2.3.4"][1] -= 5
    limiter(request)  # type: ignore[arg-type]
