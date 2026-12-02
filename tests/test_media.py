"""The media store: a job's audio on local disk (edge, dev, tests) or in S3 behind a local cache (production).

The S3 path runs against moto's in-process fake: no real AWS, no credentials.
"""

import os
import shutil
import time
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
    media.reset()
    with mock_aws():
        client = boto3.client("s3", region_name=REGION)
        client.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        yield client
    media.reset()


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


@pytest.fixture
def local_store(tmp_path: Path) -> media.LocalMediaStore:
    return media.LocalMediaStore(tmp_path / "jobs")


def test_deleting_a_job_removes_its_objects_and_cache_only(s3: Any, s3_store: media.S3MediaStore) -> None:
    upload(s3_store, "gone", user_id=7)
    upload(s3_store, "kept", user_id=7)
    s3_store.delete_job({"job_id": "gone", "user_id": 7})
    assert keys(s3) == ["users/7/jobs/kept/input.wav"]
    assert not s3_store.job_dir("gone").exists()
    assert s3_store.job_dir("kept").exists()


def test_deleting_a_job_whose_owner_is_unknown_finds_it_by_id(s3: Any, s3_store: media.S3MediaStore) -> None:
    """Account deletion passes ids read from the database; a job missing from memory has no owner at hand."""
    upload(s3_store, "gone", user_id=7)
    upload(s3_store, "other", user_id=8)
    s3_store.delete_job({"job_id": "gone", "user_id": None})
    assert keys(s3) == ["users/8/jobs/other/input.wav"]


def test_deleting_a_user_removes_everything_under_their_prefix(s3: Any, s3_store: media.S3MediaStore) -> None:
    for job_id in ("a", "b"):
        upload(s3_store, job_id, user_id=7)
    upload(s3_store, "c", user_id=70)  # a prefix of 7 as text, but another user
    s3_store.delete_user(7)
    assert keys(s3) == ["users/70/jobs/c/input.wav"]


def test_local_store_keeps_files_in_the_job_folder_and_deletes_them(local_store: media.LocalMediaStore) -> None:
    job = upload(local_store, "j1")
    assert local_store.local_path(job).read_bytes() == b"RIFF-audio"
    local_store.delete_job({"job_id": "j1", "user_id": None})
    assert not local_store.job_dir("j1").exists()


@pytest.mark.parametrize("store_name", ["local_store", "s3_store"])
def test_bytes_of_counts_what_is_stored_for_the_given_jobs(store_name: str, request: pytest.FixtureRequest) -> None:
    """What the 1 GB upload buffer will count: the bytes really stored, the same answer from either store."""
    store = request.getfixturevalue(store_name)
    mine = [upload(store, "a", user_id=7, payload=b"x" * 1000), upload(store, "b", user_id=7, payload=b"y" * 234)]
    upload(store, "theirs", user_id=8, payload=b"z" * 5000)
    if store_name == "s3_store":
        shutil.rmtree(store.cache)  # S3 counts the bucket, not whatever happens to be cached
    assert store.bytes_of(mine) == 1234
    assert store.bytes_of([]) == 0


def test_s3_orphan_sweep_deletes_objects_no_job_points_at_once_past_the_cutoff(s3: Any, s3_store: media.S3MediaStore) -> None:
    """A crash between the upload and saving the job's row leaves objects nothing points at."""
    upload(s3_store, "crashed", user_id=7)
    upload(s3_store, "live", user_id=7)
    assert s3_store.sweep_orphans(time.time() - 3600, known={"live"}) == []  # too young: may be mid-upload
    assert s3_store.sweep_orphans(time.time() + 3600, known={"live"}) == ["crashed"]
    assert keys(s3) == ["users/7/jobs/live/input.wav"]
    assert not s3_store.job_dir("crashed").exists()


def test_releasing_a_job_drops_only_its_cache(s3: Any, s3_store: media.S3MediaStore) -> None:
    job = upload(s3_store, "done")
    s3_store.release(job)
    assert not s3_store.job_dir("done").exists()
    assert keys(s3) == ["users/7/jobs/done/input.wav"]


def test_trimming_the_cache_keeps_jobs_in_progress_and_recent_files(s3_store: media.S3MediaStore) -> None:
    for job_id in ("old-finished", "old-running", "recent"):
        upload(s3_store, job_id)
    stale = time.time() - 7200
    for job_id in ("old-finished", "old-running"):
        os.utime(s3_store.job_dir(job_id), (stale, stale))
    assert s3_store.trim_cache(time.time() - 3600, keep={"old-running"}) == ["old-finished"]
    assert [p.name for p in sorted(s3_store.cache.iterdir())] == ["old-running", "recent"]


def test_the_store_defaults_to_local_files_under_the_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VTT_MEDIA_STORE", raising=False)
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    store = media.current()
    assert isinstance(store, media.LocalMediaStore)
    assert store.job_dir("j1") == tmp_path / "j1"


@pytest.mark.usefixtures("s3")
def test_s3_is_chosen_by_setting_and_caches_under_the_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_MEDIA_STORE", "s3")
    monkeypatch.setenv("VTT_MEDIA_BUCKET", BUCKET)
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    store = media.current()
    assert isinstance(store, media.S3MediaStore)
    assert store.bucket == BUCKET
    assert store.job_dir("j1") == tmp_path / "j1"
    assert media.current() is store  # one client for the process, not one per request


@pytest.mark.parametrize(("kind", "bucket"), [("s3", ""), ("ftp", "x")])
def test_a_wrong_media_setting_is_refused(kind: str, bucket: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_MEDIA_STORE", kind)
    monkeypatch.setenv("VTT_MEDIA_BUCKET", bucket)
    with pytest.raises(media.MediaConfigError):
        media.current()
