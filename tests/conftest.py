"""Pytest configuration for loading environment variables."""

import asyncio
import os
import warnings
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from dotenv import load_dotenv
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool, StaticPool

from tests import TEST_SECRET_KEY

# Configure pytest-asyncio
pytest_plugins = ("pytest_asyncio",)

# Set required environment variables for API tests BEFORE any imports
os.environ.setdefault("SECRET_KEY", TEST_SECRET_KEY)
# Rate limiting is covered by its own tests; keep it out of the way of tests that sign in repeatedly
os.environ.setdefault("VTT_LOGIN_RATE_LIMIT", "0")
os.environ.setdefault("VTT_REGISTER_RATE_LIMIT", "0")
os.environ.setdefault("VTT_LOGIN_ACCOUNT_RATE_LIMIT", "0")
os.environ.setdefault("VTT_JOB_RATE_LIMIT", "0")
os.environ.setdefault("VTT_MAIL_RECIPIENT_RATE_LIMIT", "0")
os.environ.setdefault("VTT_MAIL_RATE_LIMIT", "0")
os.environ.setdefault("VTT_OAUTH_RATE_LIMIT", "0")
os.environ.setdefault("VTT_VERIFY_RESEND_LIMIT", "0")
os.environ.setdefault("VTT_JOB_ADDRESS_RATE_LIMIT", "0")
os.environ.setdefault("VTT_MAX_ACTIVE_JOBS_PER_USER", "0")  # job capacity has its own tests
os.environ.setdefault("VTT_MAX_ACTIVE_JOBS", "0")
os.environ.setdefault("VTT_STATIC_DIR", "")  # a locally built UI in vtt_server/static must not change the API tests
os.environ.setdefault("ENCRYPTION_KEY", "eZG7WcaEfouAvUvzsF8dpS1Arw-lfhjCs5LU4gzuXVE=")

# passlib (unmaintained) imports the stdlib 'crypt' module, deprecated in Python 3.12 and not ours to change.
# Import it once here under a narrow filter so the suite can run with -W error; this is the only warning filtered.
with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message="'crypt' is deprecated", category=DeprecationWarning)
    import passlib.context  # noqa: F401

# Load .env file at module import time (before pytest collection)
env_path = Path(__file__).parent.parent / ".env"
if env_path.exists():
    load_dotenv(env_path, override=False)  # Don't override test values


@pytest.fixture(autouse=True)
def _no_job_persistence():
    """Job persistence and the queue worker are covered by their own tests; keep other tests off the real database."""
    from vtt_server.jobstore import store
    from vtt_server.routes.transcription import jobs

    for job_id in [k for k, j in jobs.items() if isinstance(j, dict) and j.get("status") in {"pending", "processing"}]:
        del jobs[job_id]  # a waiting job left behind by another test would run first in the FIFO queue
    store.enabled = False
    store.session_factory = None
    yield
    store.enabled = True
    store.session_factory = None


@pytest.fixture
def inline_queue(monkeypatch):
    """Run queued jobs to completion, in order, as soon as they are submitted (deterministic, no background task).

    A plain ``TestClient(app)`` opens a fresh event loop for every request and closes it afterwards, so the real worker
    task, which lives on the loop of the request that started it, is cancelled whenever it has not finished by then.
    Tests that submit a job and then read its result use this instead of polling for a task that may have been dropped.

    The pattern for background work in tests: never ``time.sleep`` and hope. Either use this fixture (the job is done
    when the submit returns), or await the thing itself: read from the websocket (``receive_json`` blocks until the
    server sends), collect what a handler sends in an ``asyncio.Queue`` and ``await`` it, or wait on an
    ``asyncio.Event``. A ``wait_for`` deadline is a safety net, never a delay. Clean up any entry a test puts in the
    shared ``jobs`` table, because this fixture drains every waiting entry it finds.
    """
    import asyncio
    import threading

    from vtt_server import jobqueue

    def drain(self):  # noqa: ARG001
        def work():
            async def run_all():
                while queued := jobqueue.waiting(jobqueue.queue._jobs()):  # noqa: SLF001
                    await jobqueue.queue.process(queued[0])

            asyncio.run(run_all())

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()

    monkeypatch.setattr(jobqueue.JobQueue, "ensure_running", drain)


@pytest.fixture(scope="session", autouse=True)
def load_env() -> None:
    """Ensure environment variables are loaded from .env file."""
    env_path = Path(__file__).parent.parent / ".env"
    if env_path.exists():
        load_dotenv(env_path, override=False)  # Don't override test values


def _auth_dependencies(_app) -> set:  # type: ignore[no-untyped-def]
    """The auth dependency callables the routers captured at import time (FastAPI keys overrides by function identity)."""
    from vtt_server import access
    from vtt_server.routes import transcription, websockets

    return {
        transcription.get_current_active_user,
        access.get_current_active_user_header_or_query,
        websockets.get_current_active_user_header_or_query,
    }


def _apps() -> list:  # type: ignore[type-arg]
    """Every FastAPI instance tests may be using (test_static_ui reloads vtt_server.app, which creates a new one)."""
    import sys

    from fastapi import FastAPI

    import vtt_server.app  # noqa: F401

    candidates = [getattr(sys.modules.get("vtt_server.app"), "app", None), getattr(sys.modules.get("vtt_server"), "app", None)]
    apps: list = []
    for candidate in candidates:
        if isinstance(candidate, FastAPI) and all(candidate is not a for a in apps):
            apps.append(candidate)
    return apps


@pytest.fixture
def fake_auth():
    """Bypass authentication for tests that exercise job behaviour rather than access control.

    The stand-in user is an administrator, so ownership checks pass for jobs created directly in ``jobs``.
    Access-control behaviour itself is covered in tests/test_api/test_access.py with real tokens.
    """
    from vtt_server.models import User

    user = User(id=1, email="tester@example.com", hashed_password="x", is_active=True, is_superuser=True)
    user.must_change_password = False
    overridden = []
    for app in _apps():
        for call in _auth_dependencies(app):
            app.dependency_overrides[call] = lambda: user
            overridden.append((app, call))
    yield user
    for app, call in overridden:
        app.dependency_overrides.pop(call, None)


OpenDb = Callable[[Callable[[AsyncSession], Awaitable[None]]], async_sessionmaker[AsyncSession]]


POSTGRES_URL = os.getenv("VTT_TEST_POSTGRES_URL")
"""An empty scratch PostgreSQL database (``postgresql+asyncpg://user:password@host/db``): its tables are dropped freely."""


BACKENDS = ["sqlite", pytest.param("postgresql", marks=pytest.mark.skipif(not POSTGRES_URL, reason="no PostgreSQL"))]
"""Parametrize migration tests with these to run them on SQLite always and on the scratch PostgreSQL when named."""


def engine_for(backend: str) -> AsyncEngine:
    """A fresh engine on private in-memory SQLite (``"sqlite"``) or on the scratch PostgreSQL (``"postgresql"``)."""
    if backend == "postgresql":
        return create_async_engine(str(POSTGRES_URL), poolclass=NullPool)  # each asyncio.run is its own event loop
    return create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})


def scratch_engine() -> AsyncEngine:
    """A fresh engine on the test database: the scratch PostgreSQL when one is named, else private in-memory SQLite."""
    return engine_for("postgresql" if POSTGRES_URL else "sqlite")


@pytest.fixture
def memory_db() -> Iterator[OpenDb]:
    """Opens a test database with the schema created and ``seed(session)`` run; every engine is disposed afterwards.

    The database is in-memory SQLite, or the scratch PostgreSQL named by ``VTT_TEST_POSTGRES_URL``, emptied before and
    after each test.
    """
    from vtt_server.database import _seed_default_tier  # imported late: the environment above must be set first
    from vtt_server.models import User

    metadata = User.metadata  # the models' own Base: other tests reload vtt_server.database
    engines = []

    def open_db(seed: Callable[[AsyncSession], Awaitable[None]]) -> async_sessionmaker[AsyncSession]:
        engine = scratch_engine()
        engines.append(engine)
        maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        async def create_and_seed() -> None:
            async with engine.begin() as conn:
                await conn.run_sync(metadata.drop_all)  # a scratch PostgreSQL may hold a crashed run's tables
                await conn.run_sync(metadata.create_all)
                await conn.run_sync(_seed_default_tier)  # PostgreSQL enforces users.tier_name -> tiers; SQLite does not
            async with maker() as session:
                await seed(session)

        asyncio.run(create_and_seed())
        return maker

    async def drop_and_dispose(engine: AsyncEngine) -> None:
        async with engine.begin() as conn:
            await conn.run_sync(metadata.drop_all)
        await engine.dispose()

    yield open_db
    for engine in engines:
        asyncio.run(drop_and_dispose(engine))


@pytest.fixture
def restore_auth_module() -> Iterator[None]:
    """Use in tests that reload ``vtt_server.auth`` under odd settings: puts the test configuration back afterwards.

    A reload that raises, or that runs in dev mode, leaves ``SECRET_KEY`` None or the development key behind for every
    test that runs later, so tests that sign tokens with ``TEST_SECRET_KEY`` pass alone and fail in the full suite.
    """
    yield
    import importlib

    from vtt_server import auth

    mp = pytest.MonkeyPatch()
    mp.setenv("SECRET_KEY", TEST_SECRET_KEY)
    mp.setenv("JWT_ALGORITHM", "")
    mp.delenv("VTT_TRANSCRIBE_DEV_MODE", raising=False)
    try:
        importlib.reload(auth)
    finally:
        mp.undo()


MEDIA_REGION = "eu-west-2"
MEDIA_BUCKET = "vtt-media-test"


@pytest.fixture
def fake_s3(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """moto's in-process S3 with an empty media bucket (no real AWS, no real credentials); yields a client for it."""
    import boto3
    from moto import mock_aws

    from vtt_server import media

    for name, value in (
        ("AWS_ACCESS_KEY_ID", "testing"),
        ("AWS_SECRET_ACCESS_KEY", "testing"),
        ("AWS_DEFAULT_REGION", MEDIA_REGION),
        ("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent"),
        ("AWS_CONFIG_FILE", "/nonexistent"),
    ):
        monkeypatch.setenv(name, value)
    media.reset()  # no client may outlive the fake it was made for
    with mock_aws():
        client = boto3.client("s3", region_name=MEDIA_REGION)
        client.create_bucket(Bucket=MEDIA_BUCKET, CreateBucketConfiguration={"LocationConstraint": MEDIA_REGION})
        yield client
    media.reset()
