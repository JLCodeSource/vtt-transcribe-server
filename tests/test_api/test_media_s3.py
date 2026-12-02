"""Production's media path end to end through the API: uploads land in S3, the box keeps only a cache it can lose.

Runs against moto's in-process fake S3 (no real AWS).
"""

import asyncio
import shutil
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests import TEST_SECRET_KEY
from tests.conftest import OpenDb
from tests.test_api.test_queue import PASSWORD, login, submit
from vtt_server import jobqueue, media
from vtt_server.app import app
from vtt_server.auth import get_password_hash
from vtt_server.database import get_db
from vtt_server.jobstore import store
from vtt_server.models import User
from vtt_server.routes import transcription as tx

REGION = "eu-west-2"
BUCKET = "vtt-media-test"


@pytest.fixture
def s3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for name, value in (
        ("AWS_ACCESS_KEY_ID", "testing"),
        ("AWS_SECRET_ACCESS_KEY", "testing"),
        ("AWS_DEFAULT_REGION", REGION),
        ("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent"),
        ("AWS_CONFIG_FILE", "/nonexistent"),
        ("VTT_MEDIA_STORE", "s3"),
        ("VTT_MEDIA_BUCKET", BUCKET),
        ("VTT_DATA_DIR", str(tmp_path / "cache")),
    ):
        monkeypatch.setenv(name, value)
    media.reset()
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        yield client
    media.reset()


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
        session.add(User(username="alice", email="alice@example.com", hashed_password=get_password_hash(PASSWORD)))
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


def test_an_upload_is_stored_in_s3_under_its_owner(client: TestClient, s3: Any) -> None:
    job_id = submit(client, login(client, "alice"))["job_id"]
    owner = tx.jobs[job_id]["user_id"]
    assert objects(s3) == {f"users/{owner}/jobs/{job_id}/input.mp3": b"audio"}


def test_the_worker_refetches_a_lost_cache_and_drops_it_when_done(client: TestClient) -> None:
    job_id = submit(client, login(client, "alice"))["job_id"]
    cache = media.current().job_dir(job_id)
    shutil.rmtree(cache)  # the box restarted, or the cache was trimmed, before the job ran
    heard: list[bytes] = []

    class Transcriber:
        def detect_language(self, path: Any) -> str:
            heard.append(Path(path).read_bytes())
            return "en"

        def transcribe(self, _path: Any) -> str:
            return "[00:00 - 00:01] hello"

    with patch.object(tx, "make_transcriber", return_value=Transcriber()):
        asyncio.run(tx.run_job(tx.jobs[job_id]))
    assert tx.jobs[job_id]["status"] == "completed", tx.jobs[job_id].get("error")
    assert heard == [b"audio"]
    assert not cache.exists()  # nothing of the user's is left on the box once the job is done
