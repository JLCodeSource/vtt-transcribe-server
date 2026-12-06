"""Tickets over HTTP: minted by a signed-in owner, then used in place of the login token in clip, download and WS URLs."""

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect

from tests.test_api.conftest import PASSWORD
from vtt_server import tickets, versions
from vtt_server.app import app
from vtt_server.routes.transcription import jobs

ALICE = 2
CLIP = "/api/jobs/j1/speakers/SPEAKER_00/clip"
DOWNLOAD = "/api/jobs/j1/download"


@pytest.fixture
def client(three_users: async_sessionmaker[AsyncSession], tmp_path: Path) -> TestClient:  # noqa: ARG001
    tickets._live.clear()
    job: dict[str, Any] = {
        "job_id": "j1",
        "user_id": ALICE,
        "status": "completed",
        "filename": "a.wav",
        "result": "[00:00:00 - 00:00:02] Hello",
        "segments": [{"start": 0, "end": 2, "text": "Hello", "speaker": "SPEAKER_00"}],
    }
    versions.migrate(job)
    audio = tmp_path / "in.wav"
    audio.write_bytes(b"x")
    job["audio_path"] = str(audio)
    jobs["j1"] = job
    return TestClient(app)


def login(client: TestClient, name: str) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": f"{name}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def mint(client: TestClient, who: str, purpose: str, job_id: str = "j1") -> str:
    r = client.post(f"/api/jobs/{job_id}/ticket", json={"purpose": purpose}, headers=login(client, who))
    assert r.status_code == 200, r.text
    return r.json()["ticket"]


def get_clip(client: TestClient, **kwargs: Any) -> Any:
    with patch("vtt_server.routes.speakers.subprocess.run", return_value=MagicMock(returncode=0, stdout=b"RIFFwav")):
        return client.get(CLIP, **kwargs)


def test_owner_gets_a_ticket_with_its_lifetime(client: TestClient) -> None:
    r = client.post("/api/jobs/j1/ticket", json={"purpose": "download"}, headers=login(client, "alice"))
    assert r.status_code == 200
    assert r.json()["expires_in"] == tickets.TTL_SECONDS["download"]
    assert r.json()["ticket"]


def test_a_ticket_needs_a_known_purpose(client: TestClient) -> None:
    r = client.post("/api/jobs/j1/ticket", json={"purpose": "everything"}, headers=login(client, "alice"))
    assert r.status_code == 422


def test_another_user_cannot_get_a_ticket_for_the_job(client: TestClient) -> None:
    r = client.post("/api/jobs/j1/ticket", json={"purpose": "clip"}, headers=login(client, "bob"))
    assert r.status_code == 404
    assert tickets._live == {}


def test_a_ticket_cannot_be_asked_for_without_login(client: TestClient) -> None:
    assert client.post("/api/jobs/j1/ticket", json={"purpose": "clip"}).status_code == 401


def test_a_clip_ticket_plays_the_clip_again_and_again(client: TestClient) -> None:
    ticket = mint(client, "alice", "clip")
    for _ in range(3):  # an <audio> element seeks by asking for the same URL again
        r = get_clip(client, params={"ticket": ticket})
        assert r.status_code == 200
        assert r.content == b"RIFFwav"


def test_a_download_ticket_downloads_once(client: TestClient) -> None:
    ticket = mint(client, "alice", "download")
    assert client.get(DOWNLOAD, params={"ticket": ticket}).status_code == 200
    assert client.get(DOWNLOAD, params={"ticket": ticket}).status_code == 401


def test_a_ticket_is_for_one_purpose_only(client: TestClient) -> None:
    download = mint(client, "alice", "download")
    assert get_clip(client, params={"ticket": download}).status_code == 401
    clip = mint(client, "alice", "clip")
    assert client.get(DOWNLOAD, params={"ticket": clip}).status_code == 401


def test_a_ticket_is_for_one_job_only(client: TestClient) -> None:
    jobs["j2"] = {**jobs["j1"], "job_id": "j2"}
    ticket = mint(client, "alice", "download", "j1")
    assert client.get("/api/jobs/j2/download", params={"ticket": ticket}).status_code == 401


def test_a_ticket_does_not_open_other_routes(client: TestClient) -> None:
    ticket = mint(client, "alice", "clip")
    assert client.get("/api/jobs/j1", params={"ticket": ticket}).status_code == 401
    assert client.get("/api/jobs/j1/segments", params={"ticket": ticket}).status_code == 401
    assert client.delete("/api/jobs/j1", params={"ticket": ticket}).status_code == 401
    assert "j1" in jobs


def test_a_ticket_is_not_a_bearer_token(client: TestClient) -> None:
    ticket = mint(client, "alice", "clip")
    assert client.get("/api/jobs/j1", headers={"Authorization": f"Bearer {ticket}"}).status_code == 401
    assert client.get(DOWNLOAD, headers={"Authorization": f"Bearer {ticket}"}).status_code == 401


def test_an_expired_ticket_is_refused(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    ticket = mint(client, "alice", "download")
    later = tickets._now() + tickets.TTL_SECONDS["download"] + 1
    monkeypatch.setattr(tickets, "_now", lambda: later)
    assert client.get(DOWNLOAD, params={"ticket": ticket}).status_code == 401


def test_a_ticket_still_means_its_owner_so_others_jobs_stay_closed(client: TestClient) -> None:
    """Bob's ticket for his own purpose cannot be pointed at alice's job: tickets are bound to the job they were issued for."""
    jobs["b1"] = {**jobs["j1"], "job_id": "b1", "user_id": 3}
    ticket = mint(client, "bob", "download", "b1")
    assert client.get("/api/jobs/j1/download", params={"ticket": ticket}).status_code == 401


def test_a_ticket_for_a_deactivated_user_is_refused(client: TestClient) -> None:
    ticket = mint(client, "alice", "download")
    admin = login(client, "admin")
    assert client.post("/admin/users/2/deactivate", headers=admin).status_code == 200
    assert client.get(DOWNLOAD, params={"ticket": ticket}).status_code in (400, 401)


def test_websocket_connects_with_a_single_use_ticket(client: TestClient) -> None:
    ticket = mint(client, "alice", "ws")
    with client.websocket_connect(f"/ws/jobs/j1?ticket={ticket}") as ws:
        assert ws.receive_json()["job_id"] == "j1"
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/ws/jobs/j1?ticket={ticket}"):
        pass


def test_websocket_refuses_a_ticket_for_another_purpose(client: TestClient) -> None:
    ticket = mint(client, "alice", "clip")
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/ws/jobs/j1?ticket={ticket}"):
        pass
