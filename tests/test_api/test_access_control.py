"""Cross-user audit: every route that takes a job, version, export, download or key id refuses other users.

User bob must get 404 (never 403) for alice's ids, exactly as for an id that does not exist, and nothing of alice's
may change. Administrators may reach every job. Deleting a user removes their data.
"""

import copy
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect

from tests.conftest import OpenDb
from vtt_server import versions
from vtt_server.app import app
from vtt_server.auth import get_password_hash
from vtt_server.database import get_db
from vtt_server.models import APIKey, TranscriptionJob, User
from vtt_server.routes.transcription import jobs

PASSWORD = "correct-horse-battery"
ADMIN, ALICE, BOB = 1, 2, 3


class Env:
    def __init__(self, client: TestClient, maker: async_sessionmaker[AsyncSession]) -> None:
        self.client = client
        self.maker = maker

    def login(self, username: str) -> dict[str, str]:
        r = self.client.post("/auth/token", data={"username": username, "password": PASSWORD})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def env(memory_db: OpenDb, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    async def seed(db: AsyncSession) -> None:
        hashed = get_password_hash(PASSWORD)
        db.add(User(username="admin", email="admin@example.com", hashed_password=hashed, is_superuser=True))
        db.add(User(username="alice", email="alice@example.com", hashed_password=hashed))
        db.add(User(username="bob", email="bob@example.com", hashed_password=hashed))
        await db.commit()

    maker = memory_db(seed)

    async def override() -> AsyncGenerator[AsyncSession, None]:
        async with maker() as db:
            yield db

    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    app.dependency_overrides[get_db] = override
    saved = dict(jobs)
    jobs.clear()
    try:
        yield Env(TestClient(app), maker)
    finally:
        jobs.clear()
        jobs.update(saved)
        app.dependency_overrides.clear()


def alices_job(job_id: str = "j1") -> dict[str, Any]:
    """A finished job owned by alice with one translation, two diarizations and stored audio on disk."""
    job: dict[str, Any] = {
        "job_id": job_id,
        "user_id": ALICE,
        "status": "completed",
        "filename": "a.wav",
        "result": "[00:00:00 - 00:00:02] Hello",
        "segments": [{"start": 0, "end": 2, "text": "Hello", "speaker": "SPEAKER_00"}],
    }
    versions.migrate(job)
    jobs[job_id] = job
    return job


# Every route that takes a job id (user_id comes from the token, so only the id is guessable).
JOB_ROUTES = [
    ("GET", "/api/jobs/j1", None),
    ("DELETE", "/api/jobs/j1", None),
    ("POST", "/api/jobs/j1/cancel", None),
    ("PUT", "/api/jobs/j1/retention", {"mode": "keep"}),
    ("GET", "/api/jobs/j1/download", None),
    ("GET", "/api/jobs/j1/download?format=json&language=original", None),
    ("GET", "/api/jobs/j1/versions", None),
    ("GET", "/api/jobs/j1/segments", None),
    ("GET", "/api/jobs/j1/speakers", None),
    ("GET", "/api/jobs/j1/speakers/SPEAKER_00/clip", None),
    ("PUT", "/api/jobs/j1/speakers/names", {"names": {"SPEAKER_00": "Mallory"}}),
    ("PUT", "/api/jobs/j1/speakers/SPEAKER_00", {"name": "Mallory"}),
    ("POST", "/api/jobs/j1/speakers/merge", {"source_ids": ["SPEAKER_00"], "target_id": "SPEAKER_01"}),
    ("POST", "/api/jobs/j1/speakers/SPEAKER_00/split", {"segment_indices": [0]}),
    ("POST", "/api/jobs/j1/rediarize", {}),
    ("PUT", "/api/jobs/j1/diarizations/active", {"id": "d1"}),
    ("PUT", "/api/jobs/j1/diarizations/d1", {"label": "Mallory"}),
    ("DELETE", "/api/jobs/j1/diarizations/d1", None),
    ("DELETE", "/api/jobs/j1/translations/fr", None),
    ("POST", "/api/jobs/j1/translate", {"target_language": "fr"}),
]


@pytest.mark.parametrize(("method", "path", "body"), JOB_ROUTES, ids=[f"{m} {p}" for m, p, _ in JOB_ROUTES])
def test_other_user_gets_404_and_nothing_changes(env: Env, method: str, path: str, body: Any) -> None:
    job = alices_job()
    before = copy.deepcopy(job)
    r = env.client.request(method, path, json=body, headers=env.login("bob"))
    assert r.status_code == 404, r.text
    assert r.json() == {"detail": "Job not found"} or r.json().get("detail") == "Job not found"
    assert jobs["j1"] == before


@pytest.mark.parametrize(("method", "path", "body"), JOB_ROUTES, ids=[f"{m} {p}" for m, p, _ in JOB_ROUTES])
def test_unknown_id_and_other_users_id_look_the_same(env: Env, method: str, path: str, body: Any) -> None:
    alices_job()
    bob = env.login("bob")
    theirs = env.client.request(method, path, json=body, headers=bob)
    nothing = env.client.request(method, path.replace("/j1", "/nope"), json=body, headers=bob)
    assert (theirs.status_code, theirs.json()) == (nothing.status_code, nothing.json())


def test_owner_and_admin_reach_the_job_routes(env: Env) -> None:
    alices_job()
    for who in ("alice", "admin"):
        headers = env.login(who)
        assert env.client.get("/api/jobs/j1", headers=headers).status_code == 200
        assert env.client.get("/api/jobs/j1/versions", headers=headers).status_code == 200
        assert env.client.get("/api/jobs/j1/download", headers=headers).status_code == 200


def test_admin_can_delete_any_job_and_non_admin_cannot_list_everyones(env: Env) -> None:
    alices_job()
    assert env.client.get("/api/jobs?all=true", headers=env.login("bob")).json()["jobs"] == []
    assert [j["job_id"] for j in env.client.get("/api/jobs?all=true", headers=env.login("admin")).json()["jobs"]] == ["j1"]
    assert env.client.delete("/api/jobs/j1", headers=env.login("admin")).status_code == 204
    assert "j1" not in jobs


def test_job_list_shows_only_own_jobs(env: Env) -> None:
    alices_job()
    assert env.client.get("/api/jobs", headers=env.login("bob")).json()["jobs"] == []
    assert len(env.client.get("/api/jobs", headers=env.login("alice")).json()["jobs"]) == 1


def test_query_token_of_another_user_is_refused_on_clips_and_not_accepted_on_downloads(env: Env) -> None:
    alices_job()
    bob = env.login("bob")["Authorization"].split(" ", 1)[1]
    assert env.client.get("/api/jobs/j1/speakers/SPEAKER_00/clip", params={"access_token": bob}).status_code == 404
    assert env.client.get("/api/jobs/j1/download", params={"access_token": bob}).status_code == 401  # header only


def test_websocket_refuses_another_users_job(env: Env) -> None:
    alices_job()
    token = env.login("bob")["Authorization"].split(" ", 1)[1]
    with env.client.websocket_connect(f"/ws/jobs/j1?access_token={token}") as ws:
        assert ws.receive_json() == {"error": "Job not found", "job_id": "j1"}
    with pytest.raises(WebSocketDisconnect), env.client.websocket_connect("/ws/jobs/j1"):
        pass


# ---- job history (database rows) and API keys --------------------------------------------------------------------


async def _seed_history(maker: async_sessionmaker[AsyncSession]) -> int:
    async with maker() as db:
        db.add(TranscriptionJob(job_id="h1", user_id=ALICE, filename="a.wav", status="completed", transcript="secret"))
        key = APIKey(user_id=ALICE, service="openai", encrypted_key="x", key_name="k")
        db.add(key)
        await db.commit()
        return key.id


def test_history_routes_are_per_user(env: Env) -> None:
    import asyncio

    asyncio.run(_seed_history(env.maker))
    bob, alice = env.login("bob"), env.login("alice")
    assert env.client.get("/user/jobs/", headers=bob).json() == []
    assert env.client.get("/user/jobs/stats/summary", headers=bob).json()["total_jobs"] == 0
    assert env.client.get("/user/jobs/h1", headers=bob).status_code == 404
    assert env.client.delete("/user/jobs/h1", headers=bob).status_code == 404
    assert env.client.get("/user/jobs/h1", headers=alice).json()["transcript"] == "secret"
    assert env.client.get("/user/jobs/h1", headers=env.login("admin")).status_code == 404  # history is private to its owner


def test_api_keys_are_per_user(env: Env) -> None:
    import asyncio

    key_id = asyncio.run(_seed_history(env.maker))
    bob, alice = env.login("bob"), env.login("alice")
    assert env.client.get("/api-keys/", headers=bob).json() == []
    assert env.client.get(f"/api-keys/{key_id}", headers=bob).status_code == 404
    assert env.client.delete(f"/api-keys/{key_id}", headers=bob).status_code == 404
    assert env.client.get(f"/api-keys/{key_id}", headers=alice).status_code == 200


# ---- admin routes need an administrator -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/admin/users"),
        ("GET", "/admin/users/2"),
        ("POST", "/admin/users/2/deactivate"),
        ("POST", "/admin/users/2/reset-password"),
        ("POST", "/admin/users/2/make-admin"),
        ("DELETE", "/admin/users/2"),
    ],
)
def test_admin_routes_refuse_ordinary_users(env: Env, method: str, path: str) -> None:
    r = env.client.request(method, path, headers=env.login("bob"))
    assert r.status_code == 403


# ---- deleted users ----------------------------------------------------------------------------------------------


def _user_has_nothing_left(env: Env, user_id: int, job_id: str, data_dir: Path) -> None:
    import asyncio

    async def rows() -> tuple[list[Any], list[Any], Any]:
        async with env.maker() as db:
            history = (await db.execute(select(TranscriptionJob).where(TranscriptionJob.user_id == user_id))).scalars().all()
            keys = (await db.execute(select(APIKey).where(APIKey.user_id == user_id))).scalars().all()
            return list(history), list(keys), await db.get(User, user_id)

    history, keys, user = asyncio.run(rows())
    assert (history, keys, user) == ([], [], None)
    assert job_id not in jobs
    assert not (data_dir / job_id).exists()


def _alice_with_data(env: Env, data_dir: Path) -> None:
    import asyncio

    alices_job()
    (data_dir / "j1").mkdir()
    (data_dir / "j1" / "audio.wav").write_bytes(b"RIFF")
    asyncio.run(_seed_history(env.maker))
    jobs["j1"]["audio_path"] = str(data_dir / "j1" / "audio.wav")


def test_admin_deleting_a_user_removes_their_data(env: Env, tmp_path: Path) -> None:
    _alice_with_data(env, tmp_path)
    alice = env.login("alice")
    assert env.client.delete(f"/admin/users/{ALICE}", headers=env.login("admin")).status_code == 204
    _user_has_nothing_left(env, ALICE, "j1", tmp_path)
    assert env.client.get("/api/jobs/j1", headers=alice).status_code == 401  # the old token is dead


def test_user_deleting_their_account_removes_their_data(env: Env, tmp_path: Path) -> None:
    _alice_with_data(env, tmp_path)
    r = env.client.request("DELETE", "/api/profile", json={"password": PASSWORD}, headers=env.login("alice"))
    assert r.status_code == 204, r.text
    _user_has_nothing_left(env, ALICE, "j1", tmp_path)


def test_deleting_a_user_leaves_other_users_alone(env: Env, tmp_path: Path) -> None:
    _alice_with_data(env, tmp_path)
    jobs["b1"] = {"job_id": "b1", "user_id": BOB, "status": "completed", "filename": "b.wav", "result": "x"}
    env.client.delete(f"/admin/users/{ALICE}", headers=env.login("admin"))
    assert env.client.get("/api/jobs/b1", headers=env.login("bob")).status_code == 200

