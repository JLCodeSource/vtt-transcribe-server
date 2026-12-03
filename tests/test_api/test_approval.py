"""Account approval: sign-ups wait as pending, and a pending account can sign in but use nothing until approved."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.testclient import WebSocketDenialResponse

from tests.test_api.conftest import PASSWORD
from vtt_server.app import app
from vtt_server.routes.transcription import jobs

WAITING = "Your account is waiting for an administrator's approval."


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession]) -> TestClient:  # noqa: ARG001
    return TestClient(app)


def sign_up(client: TestClient, email: str = "carol@example.com") -> dict[str, str]:
    """Register ``email`` and sign in as it; the bearer header."""
    r = client.post("/auth/register", json={"email": email, "password": PASSWORD})
    assert r.status_code == 201, r.text
    r = client.post("/auth/token", data={"username": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _gated_routes() -> list[tuple[str, str]]:
    """Every signed-in route outside /auth and /admin, as (method, path with each path parameter set to "x")."""
    found = []
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith(("/api", "/user")):
            continue
        concrete = "/".join("x" if part.startswith("{") else part for part in path.split("/"))
        found.extend((method, concrete) for method in sorted(operations))
    return found


def test_a_new_sign_up_is_pending(client: TestClient) -> None:
    r = client.post("/auth/register", json={"email": "carol@example.com", "password": PASSWORD})
    assert r.status_code == 201
    assert r.json()["approval"] == "pending"


def test_a_pending_account_can_sign_in_and_see_that_it_waits(client: TestClient) -> None:
    me = client.get("/auth/me", headers=sign_up(client))
    assert me.status_code == 200
    assert me.json()["approval"] == "pending"


def test_existing_accounts_are_approved(client: TestClient) -> None:
    r = client.post("/auth/token", data={"username": "alice@example.com", "password": PASSWORD})
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.json()["approval"] == "approved"


@pytest.mark.parametrize(("method", "path"), _gated_routes())
def test_a_pending_account_gets_403_with_a_clear_message_everywhere(client: TestClient, method: str, path: str) -> None:
    r = client.request(method.upper(), path, headers=sign_up(client))
    assert r.status_code == 403
    assert r.json() == {"detail": WAITING}


def test_the_gate_covers_the_api() -> None:
    paths = {path for _, path in _gated_routes()}
    assert {"/api/engines", "/api/transcribe", "/api/profile", "/api/jobs/x/speakers", "/user/jobs/", "/api-keys/"} <= paths


def test_a_pending_account_cannot_open_the_websocket(client: TestClient) -> None:
    jobs["j1"] = {"job_id": "j1", "status": "completed", "filename": "a.wav", "user_id": 4}
    token = sign_up(client)["Authorization"].split(" ", 1)[1]
    with pytest.raises(WebSocketDenialResponse) as refused, client.websocket_connect(f"/ws/jobs/j1?access_token={token}"):
        pass
    assert refused.value.status_code == 403
    assert refused.value.json() == {"detail": WAITING}
