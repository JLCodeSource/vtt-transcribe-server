"""The rolling upload buffer: queued and processing recordings plus retained outputs count against it, and an upload
that would pass it is refused with a 413 that says how much is free. Capacity refills as jobs finish and outputs go."""

import asyncio
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.conftest import MEDIA_BUCKET
from tests.test_api.conftest import PASSWORD, add_job
from tests.test_api.test_tiers import put_in_tier
from vtt_server import access, jobqueue, retention
from vtt_server.app import app
from vtt_server.routes import transcription as tx

GIB = 1024**3


@pytest.fixture(params=["local", "s3"])
def client(
    request: pytest.FixtureRequest,
    three_users: async_sessionmaker[AsyncSession],  # noqa: ARG001
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    """The app over either media store, with no platform storage cap and a 10-byte buffer (uploads below are 5 bytes)."""
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("VTT_USER_STORAGE_QUOTA_BYTES", raising=False)
    monkeypatch.setenv("VTT_UPLOAD_BUFFER_BYTES", "10")
    if request.param == "s3":
        request.getfixturevalue("fake_s3")
        monkeypatch.setenv("VTT_MEDIA_STORE", "s3")
        monkeypatch.setenv("VTT_MEDIA_BUCKET", MEDIA_BUCKET)
    else:
        monkeypatch.delenv("VTT_MEDIA_STORE", raising=False)
    with patch.object(jobqueue.JobQueue, "ensure_running"):  # queued jobs stay queued: no worker runs them
        yield TestClient(app)


def bearer(client: TestClient, name: str = "alice") -> dict[str, str]:
    r = client.post("/auth/token", data={"username": f"{name}@example.com", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def upload(client: TestClient, headers: dict[str, str], body: bytes = b"audio") -> Any:
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        return client.post(
            "/api/transcribe", headers=headers, files={"file": ("a.mp3", body, "audio/mpeg")}, data={"engine": "local"}
        )


def stored_files(client: TestClient) -> int:
    """How many files the media store holds (the upload folder, or the bucket's objects)."""
    from vtt_server import media

    store = media.current()
    if isinstance(store, media.S3MediaStore):
        return len(list(store._keys("users/")))  # noqa: SLF001
    return len(list(store.root.glob("*/input.*")))


# ---- the size of the buffer ----


def user_in(tier_bytes: int | None) -> Any:
    return SimpleNamespace(tier=SimpleNamespace(buffer_bytes=tier_bytes))


def test_the_buffer_is_one_gigabyte_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VTT_UPLOAD_BUFFER_BYTES", raising=False)
    assert access.buffer_cap(user_in(None)) == GIB


def test_the_platform_setting_sizes_it_and_zero_turns_it_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_UPLOAD_BUFFER_BYTES", "500")
    assert access.buffer_cap(user_in(None)) == 500
    monkeypatch.setenv("VTT_UPLOAD_BUFFER_BYTES", "0")
    assert access.buffer_cap(user_in(None)) is None


def test_the_smaller_of_the_tier_and_the_platform_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_UPLOAD_BUFFER_BYTES", "500")
    assert access.buffer_cap(user_in(200)) == 200
    assert access.buffer_cap(user_in(900)) == 500
    monkeypatch.setenv("VTT_UPLOAD_BUFFER_BYTES", "0")
    assert access.buffer_cap(user_in(200)) == 200


# ---- the 413 ----


def test_an_upload_that_fills_the_buffer_exactly_passes_and_one_byte_more_is_refused(client: TestClient) -> None:
    alice = bearer(client)
    assert upload(client, alice, b"x" * 11).status_code == 413  # one byte over
    assert stored_files(client) == 0  # and nothing was kept
    assert upload(client, alice, b"x" * 10).status_code == 200  # exactly the buffer


def test_the_refusal_says_how_much_is_free_and_when_it_refills(client: TestClient) -> None:
    alice = bearer(client)
    assert upload(client, alice).status_code == 200
    refused = upload(client, alice, b"x" * 6)
    assert refused.status_code == 413
    detail = refused.json()["detail"]
    assert "5 of 10 bytes" in detail  # what is free, of the whole buffer
    assert "refill" in detail
    assert "finish" in detail
    assert "expire" in detail
    assert stored_files(client) == 1


def test_the_buffer_is_per_user(client: TestClient) -> None:
    assert upload(client, bearer(client), b"x" * 10).status_code == 200
    assert upload(client, bearer(client, "bob"), b"x" * 10).status_code == 200


def test_the_tier_can_make_the_buffer_smaller(client: TestClient, three_users: async_sessionmaker[AsyncSession]) -> None:
    put_in_tier(three_users, "alice", "small", buffer_bytes=5)
    alice = bearer(client)
    assert upload(client, alice).status_code == 200
    assert upload(client, alice).status_code == 413


# ---- what counts, and what refills it ----


def test_capacity_refills_when_a_job_finishes_and_its_recording_is_released(client: TestClient) -> None:
    alice = bearer(client)
    first, second = (upload(client, alice).json()["job_id"] for _ in range(2))
    assert upload(client, alice).status_code == 413  # two queued recordings fill it
    asyncio.run(tx.finish_job(tx.jobs[first], "completed"))
    assert upload(client, alice).status_code == 200
    assert tx.jobs[second]["status"] == "pending"


def test_a_retained_output_counts_until_the_job_is_deleted(client: TestClient) -> None:
    alice = bearer(client)
    job = add_job("done", 2, result="x" * 8, retention_mode="keep")  # 8 bytes of text, 22 bytes as stored
    assert upload(client, alice, b"x" * 5).status_code == 413  # the output alone passes the buffer
    assert client.delete(f"/api/jobs/{job['job_id']}", headers=alice).status_code == 204
    assert upload(client, alice, b"x" * 10).status_code == 200


def test_capacity_refills_when_an_output_expires(client: TestClient) -> None:
    alice = bearer(client)
    now = retention.utcnow()
    add_job("old", 2, result="x" * 8, retention_mode="hold", retention_days=1, completed_at=now.isoformat())
    assert upload(client, alice, b"x" * 5).status_code == 413
    swept = asyncio.run(retention.sweep(tx.jobs, tx.remove_job, now + timedelta(days=2)))
    assert swept == ["old"]
    assert upload(client, alice, b"x" * 10).status_code == 200


def test_finished_recordings_do_not_count_but_stay_in_the_storage_cap(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = bearer(client)
    add_job("kept", 2, size=100)  # a finished job's audio, kept for speaker clips
    assert upload(client, alice, b"x" * 10).status_code == 200  # not buffered
    monkeypatch.setenv("VTT_USER_STORAGE_QUOTA_BYTES", "105")
    refused = upload(client, alice)
    assert refused.status_code == 413
    assert "storage" in refused.json()["detail"].lower()
