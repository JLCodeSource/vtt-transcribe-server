"""Production's media path end to end through the API: uploads land in S3, the box keeps only a cache it can lose.

Runs against moto's in-process fake S3 (no real AWS).
"""

import asyncio
import shutil
from collections.abc import AsyncGenerator, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests import TEST_SECRET_KEY
from tests.conftest import MEDIA_BUCKET as BUCKET
from tests.conftest import OpenDb
from tests.test_api.test_queue import PASSWORD, login, submit
from vtt_server import jobqueue, media, retention
from vtt_server.app import app
from vtt_server.auth import get_password_hash
from vtt_server.database import get_db
from vtt_server.jobstore import store
from vtt_server.models import User
from vtt_server.routes import transcription as tx


@pytest.fixture
def s3(fake_s3: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The fake S3, with the server configured the way production is."""
    monkeypatch.setenv("VTT_MEDIA_STORE", "s3")
    monkeypatch.setenv("VTT_MEDIA_BUCKET", BUCKET)
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path / "cache"))
    return fake_s3


@pytest.fixture
def clean_jobs() -> Iterator[dict[str, dict[str, Any]]]:
    saved = dict(tx.jobs)
    tx.jobs.clear()
    yield tx.jobs
    tx.jobs.clear()
    tx.jobs.update(saved)


@pytest.fixture
def client(request: pytest.FixtureRequest, memory_db: OpenDb, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    for needed in ("s3", "clean_jobs"):  # the fake S3 and its settings, and an empty job table, come first
        request.getfixturevalue(needed)

    async def seed(session: AsyncSession) -> None:
        session.add(User(email="alice@example.com", hashed_password=get_password_hash(PASSWORD)))
        await session.commit()

    maker: async_sessionmaker[AsyncSession] = memory_db(seed)
    store.enabled = True
    store.session_factory = maker
    monkeypatch.setattr("vtt_server.auth.SECRET_KEY", TEST_SECRET_KEY)

    async def override() -> AsyncGenerator[AsyncSession, None]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_db] = override
    with (
        patch.object(jobqueue.JobQueue, "ensure_running"),
        patch("vtt_server.engines.local_engine_available", return_value=True),
    ):
        yield TestClient(app)
    app.dependency_overrides.clear()
    store.enabled = False


def objects(s3: Any) -> dict[str, bytes]:
    found = s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])
    return {o["Key"]: s3.get_object(Bucket=BUCKET, Key=o["Key"])["Body"].read() for o in found}


def run_to_completion(job_id: str) -> list[bytes]:
    """Run the job through the real worker path with a fake engine; returns the audio bytes the engine was given."""
    heard: list[bytes] = []

    class Transcriber:
        def detect_language(self, path: Any) -> str:
            heard.append(Path(path).read_bytes())
            return "en"

        def transcribe(self, _path: Any) -> str:
            return "[00:00:00 - 00:00:05] hello\n[00:00:05 - 00:00:09] again"

    with patch.object(tx, "make_transcriber", return_value=Transcriber()):
        asyncio.run(tx.run_job(tx.jobs[job_id]))
    assert tx.jobs[job_id]["status"] == "completed", tx.jobs[job_id].get("error")
    return heard


def test_an_upload_is_stored_in_s3_under_its_owner(client: TestClient, s3: Any) -> None:
    job_id = submit(client, login(client, "alice"))["job_id"]
    owner = tx.jobs[job_id]["user_id"]
    assert objects(s3) == {f"users/{owner}/jobs/{job_id}/input.mp3": b"audio"}


def test_the_worker_refetches_a_lost_cache_and_drops_it_when_done(client: TestClient) -> None:
    job_id = submit(client, login(client, "alice"))["job_id"]
    cache = media.current().job_dir(job_id)
    shutil.rmtree(cache)  # the box restarted, or the cache was trimmed, before the job ran
    assert run_to_completion(job_id) == [b"audio"]
    assert not cache.exists()  # nothing of the user's is left on the box once the job is done


def test_deleting_a_job_deletes_its_audio_from_s3(client: TestClient, s3: Any) -> None:
    alice = login(client, "alice")
    gone = submit(client, alice)["job_id"]
    kept = submit(client, alice)["job_id"]
    assert client.delete(f"/api/jobs/{gone}", headers=alice).status_code == 204
    assert [k.split("/")[3] for k in objects(s3)] == [kept]


def test_retention_expiry_deletes_the_audio_from_s3(client: TestClient, s3: Any) -> None:
    job_id = submit(client, login(client, "alice"), retention_mode="delete")["job_id"]
    job = tx.jobs[job_id]
    job.update(status="completed", completed_at="2026-01-01T00:00:00+00:00")
    retention.apply_expiry(job)
    assert asyncio.run(tx.sweep_expired()) == [job_id]
    assert objects(s3) == {}


def test_account_deletion_deletes_everything_under_the_users_prefix(client: TestClient, s3: Any) -> None:
    job_id = submit(client, login(client, "alice"))["job_id"]
    owner = tx.jobs[job_id]["user_id"]
    leftover = f"users/{owner}/jobs/crashed-before-its-row/input.mp3"  # in the bucket, unknown to the server
    s3.put_object(Bucket=BUCKET, Key=leftover, Body=b"x")
    tx.purge_user_jobs(owner)
    assert objects(s3) == {}


def test_the_orphan_sweep_empties_the_bucket_of_jobs_nobody_knows(
    client: TestClient, s3: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VTT_ORPHAN_GRACE_MINUTES", "60")
    live = submit(client, login(client, "alice"))["job_id"]
    s3.put_object(Bucket=BUCKET, Key="users/1/jobs/crashed/input.mp3", Body=b"x")
    assert asyncio.run(tx.sweep_orphans()) == []  # younger than the grace: may be an upload in progress
    later = retention.utcnow() + timedelta(hours=2)
    assert asyncio.run(tx.sweep_orphans(later)) == ["crashed"]
    assert [k.split("/")[3] for k in objects(s3)] == [live]


def test_the_sweep_trims_cached_audio_of_jobs_that_are_not_running(client: TestClient) -> None:
    alice = login(client, "alice")
    done = submit(client, alice)["job_id"]
    waiting = submit(client, alice)["job_id"]
    tx.jobs[done]["status"] = "completed"  # e.g. fetched again for a speaker clip, then left in the cache
    later = retention.utcnow() + timedelta(hours=2)
    asyncio.run(tx.sweep_orphans(later))
    assert not media.current().job_dir(done).exists()
    assert media.current().job_dir(waiting).exists()  # the worker still needs it


def test_a_job_that_cannot_be_saved_leaves_nothing_in_the_bucket(client: TestClient, s3: Any) -> None:
    async def database_down(_job: Any) -> None:
        msg = "database is down"
        raise RuntimeError(msg)

    with patch.object(store, "save", database_down), pytest.raises(RuntimeError):
        submit(client, login(client, "alice"))
    assert objects(s3) == {}


def _finished_job(client: TestClient) -> tuple[str, dict[str, str]]:
    """A completed job whose cached audio was released when it finished: only the bucket has it."""
    alice = login(client, "alice")
    job_id = submit(client, alice)["job_id"]
    run_to_completion(job_id)
    assert not media.current().job_dir(job_id).exists()
    return job_id, alice


def test_rediarizing_a_finished_job_fetches_its_audio_back(client: TestClient) -> None:
    job_id, alice = _finished_job(client)
    heard: list[bytes] = []

    def diarizer(path: Path, _speakers: Any) -> list[tuple[float, float, str]]:
        heard.append(Path(path).read_bytes())
        return [(0.0, 9.0, "SPEAKER_00")]

    with patch.object(tx, "run_diarizer", diarizer):
        r = client.post(f"/api/jobs/{job_id}/rediarize", headers=alice, json={"num_speakers": 1})
    assert r.status_code == 200, r.text
    assert heard == [b"audio"]


def test_audio_gone_from_the_bucket_is_reported_as_unavailable(client: TestClient, s3: Any) -> None:
    job_id, alice = _finished_job(client)
    for key in objects(s3):
        s3.delete_object(Bucket=BUCKET, Key=key)
    r = client.post(f"/api/jobs/{job_id}/rediarize", headers=alice, json={"num_speakers": 1})
    assert r.status_code == 404
    assert "no longer available" in r.json()["detail"]


def test_stored_bytes_counts_the_users_audio_in_the_bucket(client: TestClient) -> None:
    """What the upload buffer (bead vtt-accounts-upload-buffer) will count."""
    alice = login(client, "alice")
    first = submit(client, alice)["job_id"]
    submit(client, alice)
    owner = tx.jobs[first]["user_id"]
    run_to_completion(first)  # its cache is released: the count must come from the bucket
    assert tx.stored_bytes(owner) == 2 * len(b"audio")
    assert tx.stored_bytes(owner + 1) == 0


def test_a_refused_non_media_upload_leaves_nothing_in_the_bucket_or_the_cache(
    client: TestClient, s3: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "fake"
    bin_dir.mkdir()
    script = bin_dir / "ffmpeg"
    script.write_text("#!/bin/sh\necho 'a.mp3: Invalid data found when processing input' >&2\nexit 1\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")

    refused = client.post(
        "/api/transcribe",
        headers=login(client, "alice"),
        files={"file": ("a.mp3", b"not audio", "audio/mpeg")},
        data={"engine": "local"},
    )

    assert refused.status_code == 422
    assert objects(s3) == {}
    assert not list((tmp_path / "cache").rglob("input.*"))
    assert tx.jobs == {}
