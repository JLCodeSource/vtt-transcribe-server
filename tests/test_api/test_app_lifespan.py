"""App start-up and the background sweep: lifespan, the sweep loop, the unverified sign-up purge, the edge banner."""

import asyncio
import importlib
import logging
import sys
from types import ModuleType
from typing import Any

import pytest

from tests.conftest import OpenDb
from vtt_server import database, email_verification, jobqueue
from vtt_server.database import EmailCaseConflictError


@pytest.fixture
def app_module() -> ModuleType:
    """The live ``vtt_server.app`` module (other tests reload it, so look it up when the test runs)."""
    import vtt_server.app  # noqa: F401

    return sys.modules["vtt_server.app"]


@pytest.fixture
def lifecycle(app_module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace start-up and shutdown work with recorders; returns the list of calls made, in order."""
    calls: list[str] = []

    async def init_db() -> None:
        calls.append("init_db")

    async def recover(_jobs: Any) -> None:
        calls.append("recover")

    async def stop() -> None:
        calls.append("stop")

    async def sweep_loop() -> None:
        calls.append("sweep")
        await asyncio.sleep(3600)

    monkeypatch.setattr(app_module, "init_db", init_db)
    monkeypatch.setattr(jobqueue, "recover", recover)
    monkeypatch.setattr(jobqueue.queue, "stop", stop)
    monkeypatch.setattr(app_module, "_sweep_loop", sweep_loop)
    return calls


def _run_lifespan(app_module: ModuleType) -> None:
    async def run() -> None:
        async with app_module.lifespan(app_module.app):
            await asyncio.sleep(0)  # let the sweeper task start

    asyncio.run(run())


def test_lifespan_initialises_recovers_sweeps_and_stops_the_queue(app_module: ModuleType, lifecycle: list[str]) -> None:
    """Characterisation: start-up order is database, recovery, sweeper; shutdown stops the queue."""
    _run_lifespan(app_module)
    assert lifecycle == ["init_db", "recover", "sweep", "stop"]


def test_lifespan_refuses_to_start_on_an_email_case_conflict(
    app_module: ModuleType, lifecycle: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Characterisation: ambiguous logins stop the server instead of being logged and ignored."""

    async def conflict() -> None:
        raise EmailCaseConflictError("two accounts")

    monkeypatch.setattr(app_module, "init_db", conflict)
    with pytest.raises(EmailCaseConflictError):
        _run_lifespan(app_module)
    assert "sweep" not in lifecycle


def test_lifespan_carries_on_when_database_start_up_fails(
    app_module: ModuleType, lifecycle: list[str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Characterisation: any other start-up failure is logged and the server still runs, sweeper included."""

    async def broken(_jobs: Any) -> None:
        raise RuntimeError("disk gone")

    monkeypatch.setattr(jobqueue, "recover", broken)
    with caplog.at_level(logging.ERROR):
        _run_lifespan(app_module)
    assert "Database initialisation failed" in caplog.text
    assert lifecycle == ["init_db", "sweep", "stop"]


def test_expire_unverified_does_nothing_without_a_database(app_module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(database, "AsyncSessionLocal", None)
    asyncio.run(app_module._expire_unverified())  # noqa: SLF001


def test_expire_unverified_logs_how_many_were_removed(
    app_module: ModuleType, memory_db: OpenDb, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def nothing(_db: Any) -> None:
        return None

    async def purge(_db: Any) -> int:
        return 3

    monkeypatch.setattr(database, "AsyncSessionLocal", memory_db(nothing))
    monkeypatch.setattr(email_verification, "purge_unverified", purge)
    with caplog.at_level(logging.INFO):
        asyncio.run(app_module._expire_unverified())  # noqa: SLF001
    assert "Removed 3 unverified account(s)" in caplog.text


class _StopSweepingError(Exception):
    """Raised by the fake sleep to end the endless loop after one pass."""


def _one_pass(app_module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    async def stop_after_one_pass(_seconds: float) -> None:
        raise _StopSweepingError

    monkeypatch.setenv("VTT_SWEEP_INTERVAL_SECONDS", "1")
    monkeypatch.setattr(app_module.asyncio, "sleep", stop_after_one_pass)
    with pytest.raises(_StopSweepingError):
        asyncio.run(app_module._sweep_loop())  # noqa: SLF001


def test_sweep_loop_reports_what_each_sweep_removed(
    app_module: ModuleType, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def expired() -> list[str]:
        return ["old-job"]

    async def orphans() -> list[str]:
        return ["stray-folder", "other-folder"]

    async def unverified() -> None:
        return None

    monkeypatch.setattr(app_module.transcription, "sweep_expired", expired)
    monkeypatch.setattr(app_module.transcription, "sweep_orphans", orphans)
    monkeypatch.setattr(app_module, "_expire_unverified", unverified)
    with caplog.at_level(logging.INFO):
        _one_pass(app_module, monkeypatch)
    assert "Retention sweep removed 1 job(s)" in caplog.text
    assert "Orphan sweep removed 2 leftover folder(s)" in caplog.text


def test_sweep_loop_survives_a_failed_sweep(
    app_module: ModuleType, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken() -> list[str]:
        raise RuntimeError("storage offline")

    monkeypatch.setattr(app_module.transcription, "sweep_expired", broken)
    with caplog.at_level(logging.ERROR):
        _one_pass(app_module, monkeypatch)  # reaching the sleep proves the loop carried on
    assert "Retention sweep failed" in caplog.text


def test_sweep_loop_lets_cancellation_through(app_module: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    async def cancelled() -> list[str]:
        raise asyncio.CancelledError

    monkeypatch.setattr(app_module.transcription, "sweep_expired", cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(app_module._sweep_loop())  # noqa: SLF001


def test_edge_banner_goes_first_in_a_page_with_no_body_tag(app_module: ModuleType) -> None:
    page = app_module._with_edge_banner("<p>bare fragment</p>")  # noqa: SLF001
    assert page.startswith('<div role="status" id="edge-banner"')
    assert page.endswith("<p>bare fragment</p>")


def test_the_app_still_starts_without_the_oauth_dependencies(monkeypatch: pytest.MonkeyPatch, app_module: ModuleType) -> None:
    """Characterisation: with authlib missing, the OAuth routes are left out and the rest of the API is served."""
    from fastapi.testclient import TestClient

    monkeypatch.setitem(sys.modules, "vtt_server.routes.oauth", None)  # makes ``from vtt_server.routes import oauth`` fail
    monkeypatch.delattr(sys.modules["vtt_server.routes"], "oauth")
    try:
        reloaded = importlib.reload(app_module)
        assert reloaded.OAUTH_AVAILABLE is False
        client = TestClient(reloaded.app)
        assert client.get("/health").status_code == 200
        assert client.get("/oauth/providers").status_code == 404
    finally:
        monkeypatch.undo()
        importlib.reload(sys.modules["vtt_server.app"])
