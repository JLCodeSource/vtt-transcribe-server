"""Usage: what a user has stored, counted from the media store (local folders or the bucket), as one accounting."""

import asyncio
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import MEDIA_BUCKET
from tests.test_api.conftest import add_job
from vtt_server import media, usage
from vtt_server.routes import transcription as tx


@pytest.fixture(autouse=True)
def empty_jobs() -> Iterator[None]:
    saved = dict(tx.jobs)
    tx.jobs.clear()
    yield
    tx.jobs.clear()
    tx.jobs.update(saved)


@pytest.fixture(params=["local", "s3"])
def store_name(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path / "data"))
    if request.param == "s3":
        request.getfixturevalue("fake_s3")
        monkeypatch.setenv("VTT_MEDIA_STORE", "s3")
        monkeypatch.setenv("VTT_MEDIA_BUCKET", MEDIA_BUCKET)
    else:
        monkeypatch.delenv("VTT_MEDIA_STORE", raising=False)
    assert isinstance(media.current(), media.S3MediaStore) == (request.param == "s3")
    return str(request.param)


def used(user_id: int) -> usage.Usage:
    return asyncio.run(usage.of_user(user_id))


@pytest.mark.usefixtures("store_name")
def test_audio_is_what_the_store_holds_not_what_the_job_claims() -> None:
    add_job("a", 1, size=40, file_size=999)
    add_job("b", 1, size=2)
    assert used(1).audio == 42


@pytest.mark.usefixtures("store_name")
def test_a_user_counts_only_their_own_jobs() -> None:
    add_job("mine", 1, size=10)
    add_job("theirs", 2, size=500)
    assert (used(1).audio, used(2).audio, used(3).audio) == (10, 500, 0)


@pytest.mark.usefixtures("store_name")
def test_in_flight_is_the_recording_of_a_queued_or_processing_job() -> None:
    add_job("q", 1, "pending", size=100)
    add_job("p", 1, "processing", size=20)
    add_job("done", 1, "completed", size=7)
    add_job("bad", 1, "failed", size=3)
    got = used(1)
    assert (got.audio, got.in_flight) == (130, 120)


@pytest.mark.usefixtures("store_name")
def test_outputs_are_the_stored_size_of_the_retained_texts() -> None:
    add_job("t", 1, result="hello")
    assert used(1).outputs == len('{"result": "hello"}')
    add_job("u", 1, result="é", translations={"fr": {"texts": ["bonjour"]}})
    assert used(1).outputs == len('{"result": "hello"}') + len(
        '{"result": "é", "translations": {"fr": {"texts": ["bonjour"]}}}'.encode()
    )


@pytest.mark.usefixtures("store_name")
def test_the_buffer_is_in_flight_recordings_plus_outputs() -> None:
    add_job("q", 1, "pending", size=100)
    add_job("done", 1, "completed", size=50, result="hello")
    got = used(1)
    assert got.buffered == 100 + len('{"result": "hello"}')


@pytest.mark.usefixtures("store_name")
def test_it_is_measured_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    add_job("a", 1, size=5)
    seen: list[int] = []
    real = usage.measure

    def spy(jobs: Any) -> Any:
        seen.append(threading.get_ident())
        return real(jobs)

    monkeypatch.setattr(usage, "measure", spy)

    async def run() -> int:
        await usage.of_user(1)
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert seen
    assert loop_thread not in seen
