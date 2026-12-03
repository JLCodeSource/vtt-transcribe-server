"""The job queue: FIFO single worker, persistence and recovery, progress, cancel, retention, email."""

import asyncio
import os
from collections.abc import AsyncGenerator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests import TEST_SECRET_KEY
from tests.conftest import OpenDb
from tests.test_api.conftest import put_audio
from tests.test_duration import fake_ffmpeg
from vtt_server import duration, jobqueue, mailer, retention, versions
from vtt_server.app import app
from vtt_server.auth import get_password_hash
from vtt_server.database import get_db
from vtt_server.jobstore import store
from vtt_server.models import User
from vtt_server.routes import transcription as tx

PASSWORD = "correct-horse-battery"


def make_job(job_id: str, user_id: int = 1, **extra: Any) -> dict[str, Any]:
    job = {"job_id": job_id, "user_id": user_id, "filename": f"{job_id}.mp3", "status": "pending", "step": "queued",
           "progress": 0.0, "queue_seq": jobqueue.next_seq(), "engine": "local", "created_at": datetime.now(UTC).isoformat(),
           "retention_mode": "hold", "retention_days": 7}  # fmt: skip
    job.update(extra)
    return job


@pytest.fixture
def clean_jobs() -> Iterator[dict[str, dict[str, Any]]]:
    saved = dict(tx.jobs)
    tx.jobs.clear()
    yield tx.jobs
    tx.jobs.clear()
    tx.jobs.update(saved)


@pytest.fixture
def db(memory_db: OpenDb) -> Iterator[async_sessionmaker[AsyncSession]]:
    async def seed(session: AsyncSession) -> None:
        hashed = get_password_hash(PASSWORD)
        session.add(User(email="alice@example.com", hashed_password=hashed))
        session.add(User(email="bob@example.com", hashed_password=hashed))
        await session.commit()

    maker = memory_db(seed)
    store.enabled = True
    store.session_factory = maker
    yield maker
    store.enabled = False


# ---- worker ----


def test_worker_runs_jobs_one_at_a_time_in_submission_order(clean_jobs: dict[str, dict[str, Any]]) -> None:
    events: list[str] = []

    all_done = asyncio.Event()

    async def fake_run(job: dict[str, Any]) -> None:
        events.append(f"start {job['job_id']}")
        job["status"] = "processing"
        await asyncio.sleep(0)  # yield: a second concurrent job would start here
        job["status"] = "completed"
        events.append(f"end {job['job_id']}")
        if all(j["status"] == "completed" for j in clean_jobs.values()):
            all_done.set()

    async def scenario() -> None:
        for name in ("a", "b", "c"):
            clean_jobs[name] = make_job(name)
        with patch.object(tx, "run_job", fake_run):
            jobqueue.queue.ensure_running()
            await asyncio.wait_for(all_done.wait(), timeout=10)  # a deadline, not a delay: returns when the last job ends
        await jobqueue.queue.stop()

    asyncio.run(scenario())
    assert events == ["start a", "end a", "start b", "end b", "start c", "end c"]


def test_queue_position_and_cancel_waiting_job(clean_jobs: dict[str, dict[str, Any]]) -> None:
    first, second, third = (make_job(n) for n in "abc")
    clean_jobs.update(a=first, b=second, c=third)
    first["status"] = "processing"
    assert jobqueue.queue_position(clean_jobs, first) is None
    assert jobqueue.queue_position(clean_jobs, second) == 1
    assert jobqueue.queue_position(clean_jobs, third) == 2
    assert jobqueue.queue.cancel(second) == "cancelled"
    assert second["completed_at"] and second["expires_at"]
    assert jobqueue.queue_position(clean_jobs, third) == 1
    assert jobqueue.queue.cancel(first) == "processing"  # running: flagged, stops at its next checkpoint
    assert first["cancel_requested"]


def test_overall_progress_is_weighted_by_the_steps_the_job_needs() -> None:
    plain = {"diarize": False}
    full = {"diarize": True, "translate_to": "French"}
    assert jobqueue.overall(plain, "detecting", 0) == 0.0
    assert jobqueue.overall(plain, "transcribing", 0.5) == pytest.approx((0.05 + 0.3) / 0.65, abs=1e-3)
    assert jobqueue.overall(full, "diarizing", 0) == pytest.approx(0.65, abs=1e-3)
    assert jobqueue.overall(full, "translating", 1) == 1.0
    assert jobqueue.plan_for({"diarize_only": True}) == ["diarizing"]


def test_progress_callback_moves_the_bar_inside_a_step(clean_jobs: dict[str, dict[str, Any]]) -> None:
    seen: list[float] = []

    class Transcriber:
        def detect_language(self, _path: Any) -> str:
            return "en"

        def transcribe(self, _path: Any, progress_callback: Any = None) -> str:
            progress_callback(0.5, "half way")
            seen.append(clean_jobs["p"]["progress"])
            return "[00:00 - 00:05] hello"

    job = make_job("p", audio_path="/nonexistent/in.mp3")
    clean_jobs["p"] = job
    with patch.object(tx, "make_transcriber", return_value=Transcriber()):
        asyncio.run(tx._process_transcription("p", None, "p.mp3", "k"))
    assert job["status"] == "completed"
    assert job["progress"] == 1.0
    assert 0 < seen[0] < 1


def test_cores_without_progress_callback_are_called_plainly(clean_jobs: dict[str, dict[str, Any]]) -> None:
    job = make_job("q")
    mock = MagicMock(return_value="x")
    assert not jobqueue.accepts_progress(mock)
    assert jobqueue.with_progress(mock, job, "transcribing") is mock


def test_running_job_stops_at_a_checkpoint_when_cancelled(clean_jobs: dict[str, dict[str, Any]]) -> None:
    class Transcriber:
        def detect_language(self, _path: Any) -> str:
            clean_jobs["c"]["cancel_requested"] = True  # the owner cancels while we work
            return "en"

        def transcribe(self, _path: Any) -> str:  # pragma: no cover - must not be reached
            raise AssertionError("cancelled job kept running")

    clean_jobs["c"] = make_job("c", audio_path="/nonexistent/in.mp3")
    with patch.object(tx, "make_transcriber", return_value=Transcriber()):
        asyncio.run(tx._process_transcription("c", None, "c.mp3", "k"))
    assert clean_jobs["c"]["status"] == "cancelled"
    assert not clean_jobs["c"].get("cancel_requested")


# ---- persistence and recovery ----


def test_jobs_survive_a_restart_and_unfinished_ones_are_requeued(
    clean_jobs: dict[str, dict[str, Any]], db: async_sessionmaker[AsyncSession]
) -> None:
    done = make_job(
        "done", status="completed", step="done", progress=1.0, result="Alice: hi", segments=[{"start": 0, "end": 1, "text": "hi"}],
        speaker_names={"S": "Alice"}, completed_at="2026-01-01T00:00:00+00:00",
    )  # fmt: skip
    running = make_job("running", status="processing", step="transcribing", progress=0.4, secret="enc")
    waiting = make_job("waiting")

    async def scenario() -> int:
        for job in (done, running, waiting):
            await store.save(job)
        clean_jobs.clear()  # "restart"
        with patch.object(jobqueue.queue, "ensure_running"):
            return await jobqueue.recover(clean_jobs)

    assert asyncio.run(scenario()) == 2
    assert clean_jobs["done"]["status"] == "completed"
    assert clean_jobs["done"]["segments"] == [{"start": 0, "end": 1, "text": "hi"}]
    assert clean_jobs["done"]["schema"] == 2  # a job saved before versions existed is upgraded on load
    assert clean_jobs["running"]["status"] == "pending"
    assert clean_jobs["running"]["secret"] == "enc"  # the encrypted per-job key is kept until it ends
    assert [j["job_id"] for j in jobqueue.waiting(clean_jobs)] == ["running", "waiting"]  # FIFO preserved


def restart(clean_jobs: dict[str, dict[str, Any]]) -> int:
    """Simulate the server dying and starting again: forget memory, recover from the database."""

    async def scenario() -> int:
        clean_jobs.clear()
        with patch.object(jobqueue.queue, "ensure_running"):
            return await jobqueue.recover(clean_jobs)

    return asyncio.run(scenario())


def start_running(clean_jobs: dict[str, dict[str, Any]], job_id: str) -> None:
    """What the worker does when it picks a job up: mark it processing and persist that."""
    clean_jobs[job_id].update(status="processing", step="transcribing")
    asyncio.run(store.save(clean_jobs[job_id]))


def test_a_job_that_was_running_when_the_server_died_counts_the_restart(
    clean_jobs: dict[str, dict[str, Any]], db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VTT_MAX_JOB_RESTARTS", raising=False)
    asyncio.run(store.save(make_job("running", status="processing", step="transcribing")))
    asyncio.run(store.save(make_job("waiting")))

    assert restart(clean_jobs) == 2

    assert clean_jobs["running"]["restarts"] == 1
    assert "restarts" not in clean_jobs["waiting"]  # it never ran, so nothing to count
    assert restart(clean_jobs) == 2  # the pending job runs, the count is read back from the database
    assert clean_jobs["running"]["restarts"] == 1


def test_a_job_that_keeps_killing_the_server_is_failed_after_n_restarts(
    clean_jobs: dict[str, dict[str, Any]], db: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VTT_MAX_JOB_RESTARTS", "2")
    asyncio.run(store.save(make_job("loop", status="processing", step="transcribing", secret="enc")))

    for expected in (1, 2):  # re-queued twice, each time it starts and the server dies again
        assert restart(clean_jobs) == 1
        assert clean_jobs["loop"]["restarts"] == expected
        start_running(clean_jobs, "loop")

    assert restart(clean_jobs) == 0  # the third crash: no more tries
    job = clean_jobs["loop"]
    assert job["status"] == "failed"
    assert job["step"] == "failed"
    assert "stopped" in job["error"] and "memory" in job["error"]
    assert job["completed_at"]
    assert "secret" not in job
    assert asyncio.run(store.load_all())[0]["status"] == "failed"  # persisted: stays failed after another restart
    assert restart(clean_jobs) == 0
    assert clean_jobs["loop"]["status"] == "failed"


@pytest.mark.parametrize(("setting", "tries"), [("0", 0), ("1", 1), ("5", 5), ("abc", 2), ("-1", 2), ("", 2)])
def test_the_restart_limit_is_configurable_and_defaults_to_two(
    clean_jobs: dict[str, dict[str, Any]],
    db: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    tries: int,
) -> None:
    monkeypatch.setenv("VTT_MAX_JOB_RESTARTS", setting)
    asyncio.run(store.save(make_job("j", status="processing")))

    for _ in range(tries):
        assert restart(clean_jobs) == 1
        start_running(clean_jobs, "j")

    assert restart(clean_jobs) == 0
    assert clean_jobs["j"]["status"] == "failed"


def test_removing_a_job_deletes_its_row(clean_jobs: dict[str, dict[str, Any]], db: async_sessionmaker[AsyncSession]) -> None:
    async def scenario() -> list[dict[str, Any]]:
        clean_jobs["x"] = make_job("x")
        await store.save(clean_jobs["x"])
        await tx.remove_job("x")
        return await store.load_all()

    assert asyncio.run(scenario()) == []
    assert "x" not in clean_jobs


# ---- retention ----

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def finished(**extra: Any) -> dict[str, Any]:
    return make_job("f", status="completed", completed_at=NOW.isoformat(), **extra)


def test_hold_expires_after_n_days(monkeypatch: pytest.MonkeyPatch) -> None:
    job = finished(retention_mode="hold", retention_days=3)
    assert retention.compute_expiry(job) == NOW + timedelta(days=3)
    assert not retention.is_expired({**job, "expires_at": None}, NOW + timedelta(days=2, hours=23))
    assert retention.is_expired({**job, "expires_at": None}, NOW + timedelta(days=3))


def test_keep_never_expires_and_unfinished_jobs_have_no_expiry() -> None:
    assert retention.compute_expiry(finished(retention_mode="keep")) is None
    assert retention.compute_expiry(make_job("p")) is None


def test_delete_policy_uses_grace_after_download_else_a_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VTT_DELETE_GRACE_MINUTES", raising=False)
    monkeypatch.delenv("VTT_DELETE_UNDOWNLOADED_HOURS", raising=False)
    job = finished(retention_mode="delete")
    assert retention.compute_expiry(job) == NOW + timedelta(hours=24)
    job["downloaded_at"] = (NOW + timedelta(hours=1)).isoformat()
    assert retention.compute_expiry(job) == NOW + timedelta(hours=1, minutes=15)


def test_defaults_and_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VTT_DEFAULT_RETENTION_DAYS", raising=False)
    assert retention.platform_policy() == {"mode": "hold", "days": 7}
    monkeypatch.setenv("VTT_DEFAULT_RETENTION_DAYS", "30")
    assert retention.resolve(None, None, None, None) == {"mode": "hold", "days": 30}
    assert retention.resolve(None, None, "keep", None) == {"mode": "keep", "days": None}  # the user's default
    assert retention.resolve("delete", None, "keep", None) == {"mode": "delete", "days": None}  # the item wins
    assert retention.resolve("hold", None, None, None)["days"] == 30
    with pytest.raises(retention.RetentionError):
        retention.normalize("forever", None)
    with pytest.raises(retention.RetentionError):
        retention.normalize("hold", 0)


def test_sweep_deletes_only_expired_finished_jobs_with_an_injected_clock(
    clean_jobs: dict[str, dict[str, Any]], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    for name, days in (("old", 1), ("fresh", 30)):
        job = finished(retention_mode="hold", retention_days=days)
        job["job_id"] = name
        retention.apply_expiry(job)
        clean_jobs[name] = job
        tx._job_dir(name).mkdir(parents=True)
        (tx._job_dir(name) / "input.mp3").write_bytes(b"x")
    clean_jobs["kept"] = {**finished(retention_mode="keep"), "job_id": "kept"}
    clean_jobs["busy"] = make_job("busy", status="processing")
    removed = asyncio.run(tx.sweep_expired(NOW + timedelta(days=2)))
    assert removed == ["old"]
    assert set(clean_jobs) == {"fresh", "kept", "busy"}
    assert not tx._job_dir("old").exists()
    assert tx._job_dir("fresh").exists()


def test_sweep_removes_crash_leftover_dirs_with_no_job_after_the_grace_period(
    clean_jobs: dict[str, dict[str, Any]], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash between writing the audio and saving the row leaves a folder no job points at."""
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VTT_ORPHAN_GRACE_MINUTES", "60")
    now = datetime.now(UTC)
    for name, age_minutes in (("crashed", 120), ("uploading", 5), ("live", 120)):
        folder = tx._job_dir(name)
        folder.mkdir(parents=True)
        (folder / "input.mp3").write_bytes(b"x")
        stamp = (now - timedelta(minutes=age_minutes)).timestamp()
        os.utime(folder, (stamp, stamp))
    clean_jobs["live"] = make_job("live")
    (tmp_path / "stray-file.txt").write_text("not a job folder")
    removed = asyncio.run(tx.sweep_orphans(now))
    assert removed == ["crashed"]
    assert not tx._job_dir("crashed").exists()
    assert tx._job_dir("uploading").exists()  # younger than the grace period: may be mid-upload
    assert tx._job_dir("live").exists()  # has a job
    assert (tmp_path / "stray-file.txt").exists()  # only folders are touched


def _old_folder(name: str, now: datetime) -> Path:
    folder = tx._job_dir(name)
    folder.mkdir(parents=True)
    (folder / "input.mp3").write_bytes(b"x")
    stamp = (now - timedelta(hours=3)).timestamp()
    os.utime(folder, (stamp, stamp))
    return folder


def test_orphan_sweep_keeps_folders_of_jobs_that_exist_only_in_the_database(
    clean_jobs: dict[str, dict[str, Any]], db: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a restart with the database down at boot, memory is empty but the rows (and audio) are real."""
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    now = datetime.now(UTC)
    kept = _old_folder("in-db-only", now)
    leftover = _old_folder("crashed", now)
    asyncio.run(store.save(make_job("in-db-only", status="completed")))
    assert clean_jobs == {}
    assert asyncio.run(tx.sweep_orphans(now)) == ["crashed"]
    assert kept.exists()
    assert not leftover.exists()


def test_orphan_sweep_deletes_nothing_when_the_job_store_cannot_be_read(
    clean_jobs: dict[str, dict[str, Any]], db: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    now = datetime.now(UTC)
    folder = _old_folder("maybe-real", now)

    def unavailable() -> None:
        msg = "database is down"
        raise RuntimeError(msg)

    monkeypatch.setattr(store, "session_factory", unavailable)
    with caplog.at_level("WARNING"):
        assert asyncio.run(tx.sweep_orphans(now)) == []
    assert folder.exists()
    assert "orphan sweep skipped" in caplog.text.lower()


# ---- API ----


@pytest.fixture
def client(
    db: async_sessionmaker[AsyncSession], clean_jobs: dict[str, dict[str, Any]], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("vtt_server.auth.SECRET_KEY", TEST_SECRET_KEY)  # other tests reload auth

    async def override() -> AsyncGenerator[AsyncSession, None]:
        async with db() as session:
            yield session

    app.dependency_overrides[get_db] = override
    with patch.object(jobqueue.JobQueue, "ensure_running"):
        yield TestClient(app)
    app.dependency_overrides.clear()


def login(client: TestClient, name: str) -> dict[str, str]:
    r = client.post("/auth/token", data={"username": f"{name}@example.com", "password": PASSWORD})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def submit(client: TestClient, headers: dict[str, str], **data: str) -> dict[str, Any]:
    r = client.post("/api/transcribe", headers=headers, files={"file": ("a.mp3", b"audio", "audio/mpeg")},
                    data={"engine": "local", **data})  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def test_submissions_are_queued_persisted_and_listed_with_positions(client: TestClient, db: Any) -> None:
    alice = login(client, "alice")
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        first = submit(client, alice)
        second = submit(client, alice, retention_mode="keep")
    assert first["status"] == "pending"
    listing = client.get("/api/jobs", headers=alice).json()
    assert [j["job_id"] for j in listing["jobs"]] == [second["job_id"], first["job_id"]]  # newest first
    by_id = {j["job_id"]: j for j in listing["jobs"]}
    assert by_id[first["job_id"]]["queue_position"] == 1
    assert by_id[second["job_id"]]["queue_position"] == 2
    assert by_id[first["job_id"]]["step"] == "queued"
    assert by_id[first["job_id"]]["retention_mode"] == "hold"  # platform default
    assert by_id[first["job_id"]]["retention_days"] == 7
    assert by_id[second["job_id"]]["retention_mode"] == "keep"
    assert "secret" not in by_id[first["job_id"]]
    assert tx._job_dir(first["job_id"]).joinpath("input.mp3").exists()  # audio is on disk
    rows = asyncio.run(store.load_all())
    assert {r["job_id"] for r in rows} == {first["job_id"], second["job_id"]}
    assert client.get("/api/jobs", headers=login(client, "bob")).json()["jobs"] == []  # other users see nothing


def test_cancel_and_retention_endpoints(client: TestClient) -> None:
    alice = login(client, "alice")
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        job_id = submit(client, alice)["job_id"]
    changed = client.put(f"/api/jobs/{job_id}/retention", headers=alice, json={"mode": "hold", "days": 2})
    assert changed.status_code == 200 and changed.json()["retention_days"] == 2
    assert client.put(f"/api/jobs/{job_id}/retention", headers=alice, json={"mode": "bogus"}).status_code == 422
    assert client.post(f"/api/jobs/{job_id}/cancel", headers=login(client, "bob")).status_code == 404
    cancelled = client.post(f"/api/jobs/{job_id}/cancel", headers=alice)
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["expires_at"]
    assert client.post(f"/api/jobs/{job_id}/cancel", headers=alice).status_code == 409


def test_user_default_retention_applies_and_item_overrides(client: TestClient, db: Any) -> None:
    async def set_default() -> None:
        async with db() as session:
            alice = (
                await session.execute(__import__("sqlalchemy").select(User).where(User.email == "alice@example.com"))
            ).scalar_one()
            alice.retention_mode = "delete"
            await session.commit()

    asyncio.run(set_default())
    alice = login(client, "alice")
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        inherited = submit(client, alice)["job_id"]
        override = submit(client, alice, retention_mode="hold", retention_days="30")["job_id"]
        bad = client.post("/api/transcribe", headers=alice, files={"file": ("a.mp3", b"x", "audio/mpeg")},
                          data={"engine": "local", "retention_mode": "hold", "retention_days": "0"})  # fmt: skip
    assert tx.jobs[inherited]["retention_mode"] == "delete"
    assert (tx.jobs[override]["retention_mode"], tx.jobs[override]["retention_days"]) == ("hold", 30)
    assert bad.status_code == 422


def test_download_marks_the_job_downloaded_and_starts_the_delete_grace(client: TestClient) -> None:
    alice = login(client, "alice")
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        job_id = submit(client, alice, retention_mode="delete")["job_id"]
    job = tx.jobs[job_id]
    job.update(status="completed", completed_at=datetime.now(UTC).isoformat(), result="x")
    versions.set_original(job, [{"start": 0, "end": 2, "text": "hello"}])
    versions.add_diarization(job, [], None, labels=["SPEAKER_00"])
    retention.apply_expiry(job)
    before = job["expires_at"]
    assert client.get(f"/api/jobs/{job_id}/download", headers=alice).status_code == 200
    assert job["downloaded_at"]
    assert job["expires_at"] < before  # 15 minutes after download instead of 24 hours after finishing


def test_openai_key_falls_back_to_the_profile_key(clean_jobs: dict[str, dict[str, Any]], db: Any) -> None:
    from vtt_server.models import APIKey
    from vtt_server.routes.api_keys import encrypt_key

    async def scenario() -> tuple[str | None, str | None, str | None]:
        async with db() as session:
            session.add(APIKey(user_id=1, service="openai", encrypted_key=encrypt_key("sk-stored")))
            await session.commit()
        return (
            await tx.resolve_openai_key(1, None),
            await tx.resolve_openai_key(1, "sk-explicit"),
            await tx.resolve_openai_key(2, None),
        )

    assert asyncio.run(scenario()) == ("sk-stored", "sk-explicit", None)


# ---- email ----


class FakeSMTP:
    sent: list[Any] = []  # noqa: RUF012
    logins: list[tuple[str, str]] = []  # noqa: RUF012
    started_tls = False

    def __init__(self, settings: dict[str, Any]) -> None:
        self.settings = settings

    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def starttls(self, **_: Any) -> None:
        FakeSMTP.started_tls = True

    def login(self, user: str, password: str) -> None:
        FakeSMTP.logins.append((user, password))

    def send_message(self, msg: Any) -> None:
        FakeSMTP.sent.append(msg)


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[FakeSMTP]:
    FakeSMTP.sent, FakeSMTP.logins, FakeSMTP.started_tls = [], [], False
    monkeypatch.setattr(mailer, "transport_factory", FakeSMTP)
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("SMTP_USER", "mailer")
    monkeypatch.setenv("SMTP_PASSWORD", "pw")
    monkeypatch.setenv("SMTP_FROM", "VTT <vtt@example.com>")
    monkeypatch.setenv("VTT_PUBLIC_URL", "https://vtt.example.com/")
    return FakeSMTP


def test_email_is_skipped_without_smtp_and_never_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMTP_HOST", raising=False)
    assert mailer.email_configured() is False
    assert mailer.send_email_sync("a@example.com", "Hi", "text", "<p>html</p>") is False
    asyncio.run(mailer.send_request_received("a@example.com", "password", ["admin@example.com"]))  # no error, nothing sent
    mailer.notify_job_finished({"job_id": "j", "user_id": 1})


def test_email_is_sent_through_the_transport_with_text_and_html(smtp: type[FakeSMTP]) -> None:
    assert mailer.send_email_sync("alice@example.com", "Subject\r\nBcc: evil@example.com", "plain", "<b>rich</b>") is True
    msg = smtp.sent[0]
    assert msg["To"] == "alice@example.com"
    assert msg["From"] == "VTT <vtt@example.com>"
    assert "\n" not in msg["Subject"]  # no header injection
    assert msg.get_body(("plain",)).get_content().strip() == "plain"
    assert "<b>rich</b>" in msg.get_body(("html",)).get_content()
    assert smtp.started_tls
    assert smtp.logins == [("mailer", "pw")]


def test_send_failures_are_logged_not_raised(smtp: type[FakeSMTP], monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_settings: dict[str, Any]) -> None:
        raise OSError("connection refused")

    monkeypatch.setattr(mailer, "transport_factory", boom)
    assert mailer.send_email_sync("a@example.com", "Hi", "t", "<p>t</p>") is False


def test_job_message_links_to_the_job_and_escapes_html(smtp: type[FakeSMTP]) -> None:
    job = {"job_id": "abc", "filename": "<script>.mp3", "status": "completed", "expires_at": "2026-06-08T12:00:00+00:00"}
    subject, text, body = mailer.job_message(job)
    assert "https://vtt.example.com/?job=abc" in text and "https://vtt.example.com/?job=abc" in body
    assert "<script>" not in body
    assert text.startswith("Hello,\n")  # no login name to greet by
    assert "2026-06-08" in text
    failed = mailer.job_message({"job_id": "x", "filename": "f.mp3", "status": "failed", "error": "boom"})
    assert "failed" in failed[0].lower()
    assert "boom" in failed[1]


def test_finished_job_emails_the_owner_unless_opted_out(
    smtp: type[FakeSMTP], clean_jobs: dict[str, dict[str, Any]], db: Any
) -> None:
    async def scenario(*, opt_out: bool) -> None:
        if opt_out:
            async with db() as session:
                alice = await session.get(User, 1)
                alice.notify_job_ready = False
                await session.commit()
        job = make_job("n", user_id=1, status="processing")
        clean_jobs["n"] = job
        await tx.finish_job(job, "completed")
        await asyncio.gather(*list(mailer._tasks))

    asyncio.run(scenario(opt_out=False))
    assert len(smtp.sent) == 1
    assert smtp.sent[0]["To"] == "alice@example.com"
    smtp.sent.clear()
    asyncio.run(scenario(opt_out=True))
    assert smtp.sent == []


def test_attach_progress_sets_the_core_attribute_and_reports_within_the_step() -> None:
    job = make_job("a", diarize=True)
    obj = MagicMock()
    callback = jobqueue.attach_progress(obj, job, "diarizing")
    assert obj.progress_callback is callback
    callback(0.5, "Identifying speakers")
    assert job["progress"] == jobqueue.overall(job, "diarizing", 0.5)
    assert job["message"] == "Identifying speakers"
    job["cancel_requested"] = True
    with pytest.raises(jobqueue.JobCancelled):
        callback(0.6, "x")  # a cancel aborts the engine at its next report


def test_run_diarizer_hands_the_callback_to_the_backend() -> None:
    backend = MagicMock()
    backend.diarize_audio.return_value = []
    cb = MagicMock()
    with patch.object(tx, "build_diarizer", return_value=backend):
        tx.run_diarizer(MagicMock(), 2, cb)
    assert backend.progress_callback is cb


def test_storage_cap_refuses_a_submit_that_would_pass_it_and_allows_exactly_the_cap(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("VTT_USER_STORAGE_QUOTA_BYTES", "10")  # each upload below is 5 bytes
    alice, bob = login(client, "alice"), login(client, "bob")
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        submit(client, alice)
        submit(client, alice)  # 5 + 5 == the cap: still allowed
        refused = client.post(
            "/api/transcribe",
            headers=alice,
            files={"file": ("a.mp3", b"audio", "audio/mpeg")},
            data={"engine": "local"},
        )
        assert refused.status_code == 413
        assert "storage" in refused.json()["detail"].lower()
        assert len(list(tmp_path.glob("*/input.mp3"))) == 2  # the refused upload left nothing behind
        assert len(list(tmp_path.iterdir())) == 2
        submit(client, bob)  # the cap is per user


def test_storage_cap_message_names_usage_and_cap_in_mb(client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    mib = 1024 * 1024
    monkeypatch.setenv("VTT_USER_STORAGE_QUOTA_BYTES", str(10 * mib))
    tx.jobs["big"] = make_job("big", user_id=1, status="completed")
    put_audio(tx.jobs["big"], 10 * mib)
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        refused = client.post(
            "/api/transcribe",
            headers=login(client, "alice"),
            files={"file": ("a.mp3", b"audio", "audio/mpeg")},
            data={"engine": "local"},
        )
    assert refused.status_code == 413
    assert "10 MB of 10 MB" in refused.json()["detail"]


def test_storage_cap_is_off_when_unset(client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VTT_USER_STORAGE_QUOTA_BYTES", raising=False)
    alice = login(client, "alice")
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        for _ in range(3):
            submit(client, alice)


def test_oversized_upload_is_refused_while_streaming_and_leaves_nothing_behind(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("vtt_server.routes.transcription.MAX_FILE_SIZE", 1024)
    monkeypatch.setattr("vtt_server.routes.transcription.UPLOAD_CHUNK", 256)
    h = login(client, "alice")
    refused = client.post(
        "/api/transcribe",
        headers=h,
        files={"file": ("big.mp3", b"x" * 5000, "audio/mpeg")},
        data={"api_key": "sk-test-key-123"},
    )
    assert refused.status_code == 413
    assert "too large" in refused.json()["detail"].lower()
    assert list(tmp_path.iterdir()) == []  # the partial file and its job folder were removed


def test_upload_within_the_limit_is_stored_in_chunks(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("VTT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("vtt_server.routes.transcription.UPLOAD_CHUNK", 100)
    h = login(client, "alice")
    payload = bytes(range(256)) * 10
    queued = client.post(
        "/api/transcribe", headers=h, files={"file": ("a.mp3", payload, "audio/mpeg")}, data={"api_key": "sk-test-key-123"}
    )
    assert queued.status_code == 200
    stored = next(tmp_path.glob("*/input.mp3"))
    assert stored.read_bytes() == payload


def test_max_upload_size_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from vtt_server.routes import transcription

    monkeypatch.setenv("MAX_UPLOAD_SIZE", "12345")
    assert transcription._configured_max_upload() == 12345
    monkeypatch.setenv("MAX_UPLOAD_SIZE", "junk")
    assert transcription._configured_max_upload() == 4 * 1024**3
    monkeypatch.delenv("MAX_UPLOAD_SIZE")
    assert transcription._configured_max_upload() == 4 * 1024**3


def test_engines_reports_the_upload_limit(client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("vtt_server.routes.transcription.MAX_FILE_SIZE", 777)
    h = login(client, "alice")
    assert client.get("/api/engines", headers=h).json()["max_upload_bytes"] == 777


# ---- local jobs are refused when the audio is too long for the box ----


def probe_says(monkeypatch: pytest.MonkeyPatch, seconds: float | None) -> list[Path]:
    """Make every probe report ``seconds``; returns the list of probed paths."""
    probed: list[Path] = []

    def fake(path: Path) -> duration.MediaInfo:
        probed.append(path)
        return duration.MediaInfo(seconds=seconds, has_audio=True, is_media=True)

    monkeypatch.setattr(duration, "probe", fake)
    return probed


def post_job(client: TestClient, headers: dict[str, str], url: str = "/api/transcribe", **data: str) -> Any:
    with patch("vtt_server.engines.local_engine_available", return_value=True):
        return client.post(url, headers=headers, files={"file": ("a.mp3", b"audio", "audio/mpeg")}, data=data)


def test_a_local_job_over_the_length_limit_is_refused_before_queuing(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("VTT_LOCAL_MAX_SECONDS", raising=False)
    probe_says(monkeypatch, 750)

    refused = post_job(client, login(client, "alice"), engine="local")

    assert refused.status_code == 413
    detail = refused.json()["detail"]
    assert "12.5 minutes" in detail
    assert "10 minutes" in detail
    assert "openai" in detail.lower()
    assert tx.jobs == {}
    assert list(tmp_path.iterdir()) == []  # the refused upload left nothing behind


def test_a_local_job_at_the_limit_is_accepted(client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_LOCAL_MAX_SECONDS", "600")
    probe_says(monkeypatch, 600)

    assert post_job(client, login(client, "alice"), engine="local").status_code == 200


def test_the_limit_is_configurable(client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_LOCAL_MAX_SECONDS", "1800")
    probe_says(monkeypatch, 1500)
    alice = login(client, "alice")
    assert post_job(client, alice, engine="local").status_code == 200

    monkeypatch.setenv("VTT_LOCAL_MAX_SECONDS", "1200")
    assert post_job(client, alice, engine="local").status_code == 413


def test_zero_turns_the_limit_off_but_the_upload_is_still_probed_once(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VTT_LOCAL_MAX_SECONDS", "0")
    probed = probe_says(monkeypatch, 99999)

    assert post_job(client, login(client, "alice"), engine="local").status_code == 200
    assert len(probed) == 1  # the media check still needs the probe, so it is made once


def test_the_openai_engine_is_probed_once_but_not_length_limited(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VTT_LOCAL_MAX_SECONDS", raising=False)
    probed = probe_says(monkeypatch, 99999)

    assert post_job(client, login(client, "alice"), engine="openai", api_key="sk-test").status_code == 200
    assert len(probed) == 1


def test_diarization_only_jobs_run_on_the_box_so_they_are_limited_too(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("VTT_LOCAL_MAX_SECONDS", raising=False)
    probe_says(monkeypatch, 3600)

    refused = post_job(client, login(client, "alice"), url="/api/diarize")

    assert refused.status_code == 413
    assert "60 minutes" in refused.json()["detail"]
    assert list(tmp_path.iterdir()) == []


def test_an_unknown_length_is_let_through_and_a_hung_probe_is_refused(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("VTT_LOCAL_MAX_SECONDS", raising=False)
    alice = login(client, "alice")
    probe_says(monkeypatch, None)  # not told by ffmpeg: the job itself reports an unreadable file
    assert post_job(client, alice, engine="local").status_code == 200

    def hung(_path: Path) -> duration.MediaInfo:
        raise duration.ProbeTimeoutError

    monkeypatch.setattr(duration, "probe", hung)
    refused = post_job(client, alice, engine="local")

    assert refused.status_code == 422
    assert "length" in refused.json()["detail"].lower()
    assert len(list(tmp_path.iterdir())) == 1  # only the accepted job's folder


# ---- uploads must be audio or video: one ffmpeg probe per upload (bead vtt-security-upload-media-sniff) ----

MP3_OUTPUT = "Input #0, mp3, from 'a.mp3':\n  Duration: 00:00:02.00, start: 0.0\n  Stream #0:0: Audio: mp3, 44100 Hz, stereo"
SILENT_VIDEO_OUTPUT = (
    "Input #0, mov,mp4, from 'a.mp4':\n  Duration: 00:00:02.00, start: 0.0\n  Stream #0:0: Video: h264, 64x64"
)
NOT_MEDIA_OUTPUT = "a.mp3: Invalid data found when processing input"


def fake_probe_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str) -> Path:
    """A fake ``ffmpeg`` on PATH that prints ``output`` and appends a line to the returned file on every call."""
    bin_dir = tmp_path / "fake"
    bin_dir.mkdir()
    calls = bin_dir / "calls"
    fake_ffmpeg(bin_dir, f"echo call >> {calls}\ncat >&2 <<'EOF'\n{output}\nEOF\nexit 1")
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    return calls


def upload_dirs(data_dir: Path) -> list[Path]:
    return [p for p in data_dir.iterdir() if p.name != "fake"]


@pytest.mark.parametrize("url", ["/api/transcribe", "/api/diarize"])
def test_a_non_media_file_with_a_media_extension_is_refused_and_leaves_nothing(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, url: str
) -> None:
    fake_probe_binary(tmp_path, monkeypatch, NOT_MEDIA_OUTPUT)

    refused = post_job(client, login(client, "alice"), url=url, engine="openai", api_key="sk-test")

    assert refused.status_code == 422
    assert "audio or video" in refused.json()["detail"]
    assert tx.jobs == {}
    assert upload_dirs(tmp_path) == []


def test_media_with_no_audio_stream_is_refused(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake_probe_binary(tmp_path, monkeypatch, SILENT_VIDEO_OUTPUT)

    refused = post_job(client, login(client, "alice"), engine="openai", api_key="sk-test")

    assert refused.status_code == 422
    assert "no audio" in refused.json()["detail"].lower()
    assert upload_dirs(tmp_path) == []


def test_media_with_audio_is_accepted_after_exactly_one_ffmpeg_call(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("VTT_LOCAL_MAX_SECONDS", raising=False)
    calls = fake_probe_binary(tmp_path, monkeypatch, MP3_OUTPUT)

    accepted = post_job(client, login(client, "alice"), engine="local")  # local: the length check shares the probe

    assert accepted.status_code == 200
    assert calls.read_text().splitlines() == ["call"]


def test_without_ffmpeg_the_media_check_is_skipped_like_the_length_check(
    client: TestClient, db: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))  # no ffmpeg anywhere; the job itself will report the file

    assert post_job(client, login(client, "alice"), engine="openai", api_key="sk-test").status_code == 200


# ---- job file names fit the 255-character database column (bead vtt-security-upload-filename-length) ----


def post_named(client: TestClient, url: str, name: str) -> Any:
    data = {"engine": "openai", "api_key": "sk-test"} if url == "/api/transcribe" else {}
    return client.post(url, headers=login(client, "alice"), files={"file": (name, b"audio", "audio/mpeg")}, data=data)


@pytest.mark.parametrize("url", ["/api/transcribe", "/api/diarize"])
def test_a_file_name_over_255_characters_is_refused_with_422_and_stores_nothing(
    client: TestClient, db: Any, tmp_path: Path, url: str
) -> None:
    refused = post_named(client, url, "x" * 252 + ".mp3")  # 256 characters

    assert refused.status_code == 422
    assert "255" in refused.json()["detail"]
    assert tx.jobs == {}
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("url", ["/api/transcribe", "/api/diarize"])
def test_a_file_name_of_exactly_255_characters_is_accepted(client: TestClient, db: Any, url: str) -> None:
    assert post_named(client, url, "x" * 251 + ".mp3").status_code == 200
