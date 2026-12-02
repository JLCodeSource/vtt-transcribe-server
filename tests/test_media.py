"""The media store: a job's audio on local disk (edge, dev, tests) or in S3 behind a local cache (production).

The S3 path runs against moto's in-process fake: no real AWS, no credentials.
"""

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from vtt_server import media

REGION = "eu-west-2"
BUCKET = "vtt-media-test"


@pytest.fixture
def s3(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for name, value in (
        ("AWS_ACCESS_KEY_ID", "testing"),
        ("AWS_SECRET_ACCESS_KEY", "testing"),
        ("AWS_DEFAULT_REGION", REGION),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent")
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        yield client


@pytest.fixture
def s3_store(request: pytest.FixtureRequest, tmp_path: Path) -> media.S3MediaStore:
    request.getfixturevalue("s3")  # the fake S3 must be running before the store makes its client
    return media.S3MediaStore(BUCKET, tmp_path / "cache", region=REGION)


def upload(store: Any, job_id: str, user_id: int = 7, payload: bytes = b"RIFF-audio", name: str = "input.wav") -> dict:
    """What the upload route does: write into the job's working folder, then commit."""
    folder = store.job_dir(job_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(payload)
    job = {"job_id": job_id, "user_id": user_id, "audio_path": str(folder / name)}
    store.commit(job)
    return job


def keys(s3: Any) -> list[str]:
    return sorted(o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", []))


def test_commit_puts_the_audio_under_the_owners_prefix(s3: Any, s3_store: media.S3MediaStore) -> None:
    upload(s3_store, "j1", user_id=7)
    assert keys(s3) == ["users/7/jobs/j1/input.wav"]
    assert s3.get_object(Bucket=BUCKET, Key="users/7/jobs/j1/input.wav")["Body"].read() == b"RIFF-audio"


def test_a_lost_cache_is_fetched_back_from_s3(s3_store: media.S3MediaStore) -> None:
    job = upload(s3_store, "j1", payload=b"the real bytes")
    shutil.rmtree(s3_store.cache)  # the box lost its cache (restart, cleanup, new box)
    path = s3_store.local_path(job)
    assert path.read_bytes() == b"the real bytes"
    assert path.parent == s3_store.job_dir("j1")
