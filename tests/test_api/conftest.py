"""Fixtures shared by the API tests: three users (admin, alice, bob), an isolated job table, and a stub mail server."""

import re
from collections.abc import AsyncGenerator, Iterator
from typing import Any, Self

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.conftest import OpenDb
from vtt_server import mailer, media
from vtt_server.app import app
from vtt_server.auth import get_password_hash
from vtt_server.database import get_db
from vtt_server.models import User
from vtt_server.routes.transcription import jobs

PASSWORD = "correct-horse-battery"


@pytest.fixture
def three_users(memory_db: OpenDb) -> Iterator[async_sessionmaker[AsyncSession]]:
    """An in-memory database holding admin (id 1), alice (2) and bob (3), wired into the app, with ``jobs`` emptied."""

    async def seed(db: AsyncSession) -> None:
        hashed = get_password_hash(PASSWORD)
        db.add(User(email="admin@example.com", hashed_password=hashed, is_superuser=True))
        db.add(User(email="alice@example.com", hashed_password=hashed))
        db.add(User(email="bob@example.com", hashed_password=hashed))
        await db.commit()

    maker = memory_db(seed)

    async def override() -> AsyncGenerator[AsyncSession, None]:
        async with maker() as db:
            yield db

    app.dependency_overrides[get_db] = override
    saved = dict(jobs)
    jobs.clear()
    try:
        yield maker
    finally:
        jobs.clear()
        jobs.update(saved)
        app.dependency_overrides.clear()


@pytest.fixture
def empty_db_client(memory_db: OpenDb) -> Iterator[TestClient]:
    """A test client on an empty in-memory database (never the developer's own vtt_transcribe.db)."""

    async def no_rows(_db: AsyncSession) -> None:
        return None

    maker = memory_db(no_rows)

    async def override() -> AsyncGenerator[AsyncSession, None]:
        async with maker() as db:
            yield db

    app.dependency_overrides[get_db] = override
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Email "configured" with a stub transport; the list of messages sent."""
    sent: list[Any] = []

    class StubSMTP:
        def __init__(self, _settings: dict[str, Any]) -> None:
            pass

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def starttls(self, **_: Any) -> None:
            return None

        def login(self, *_: Any) -> None:
            return None

        def send_message(self, msg: Any) -> None:
            sent.append(msg)

    monkeypatch.setattr(mailer, "transport_factory", StubSMTP)
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    return sent


def confirm_email(client: TestClient, sent: list[Any], email: str) -> None:
    """Confirm ``email`` the way its owner would: use the token in the newest confirmation message sent to it.

    The owner chooses ``PASSWORD`` as they confirm.
    """
    mine = [m for m in sent if str(m["To"]) == email and m["Subject"] == mailer.CONFIRM_SUBJECT]
    body = str(mine[-1].get_body(preferencelist=("plain",)).get_content())
    found = re.search(r"(?:#verify-email=|Confirmation code: )([\w-]+)", body)
    assert found, body
    done = client.post("/auth/verify-email", json={"token": found.group(1), "password": PASSWORD})
    assert done.status_code == 200, done.text


def sign_up_for_id(client: TestClient, email: str) -> int:
    """Sign up as ``email`` (the server answers 201 without email, 202 with it); the new account's id, from the admin list."""
    r = client.post("/auth/register", json={"email": email, "password": PASSWORD})
    assert r.status_code in (201, 202), r.text
    pending = client.get("/admin/requests", headers=bearer(client, "admin@example.com")).json()["requests"]
    return int(next(p["id"] for p in pending if p["email"] == email))


def bearer(client: TestClient, email: str) -> dict[str, str]:
    """Sign in as ``email`` (one of the seeded users) and return the Authorization header."""
    r = client.post("/auth/token", data={"username": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def put_audio(job: dict[str, Any], size: int) -> None:
    """Store ``size`` bytes of audio for the job in whichever media store is configured (local folder or fake bucket)."""
    store = media.current()
    if isinstance(store, media.S3MediaStore):
        store.client.put_object(Bucket=store.bucket, Key=store.key({**job, "audio_path": "input.mp3"}), Body=b"a" * size)
    else:
        folder = store.job_dir(job["job_id"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "input.mp3").write_bytes(b"a" * size)


def add_job(job_id: str, user_id: int, status: str = "completed", size: int | None = None, **extra: Any) -> dict[str, Any]:
    """A job in the table, with ``size`` bytes of stored audio when given (``file_size`` is deliberately not set)."""
    job = {"job_id": job_id, "user_id": user_id, "status": status, **extra}
    jobs[job_id] = job
    if size is not None:
        put_audio(job, size)
    return job
