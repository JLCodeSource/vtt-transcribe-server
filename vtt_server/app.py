"""FastAPI application factory and configuration."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from vtt_server import database, email_verification, jobqueue, retention
from vtt_server._version import __version__
from vtt_server.cors import configure_cors
from vtt_server.database import EmailCaseConflictError, init_db
from vtt_server.routes import (
    admin,
    admin_tiers,
    api_keys,
    auth,
    health,
    jobs,
    profile,
    speakers,
    tickets,
    tokens,
    transcription,
    websockets,
)
from vtt_server.upload_limit import BodySizeLimit

# OAuth is optional - only available if authlib/httpx are installed
try:
    from vtt_server.routes import oauth

    OAUTH_AVAILABLE = True
except ImportError:
    OAUTH_AVAILABLE = False
    oauth = None  # type: ignore

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Lifespan event handler for database initialization."""
    # Startup: Initialize database tables
    try:
        await init_db()
        # Bring persisted jobs back: finished ones stay viewable, queued/running ones are re-queued
        await jobqueue.recover(transcription.jobs)
    except EmailCaseConflictError:
        raise  # the accounts need an operator: refuse to start rather than run with ambiguous logins
    except Exception:
        logger.exception("Database initialisation failed: continuing without database functionality")
    sweeper = asyncio.create_task(_sweep_loop())
    yield
    # Shutdown: stop the sweeper and the queue worker (unfinished jobs are re-queued on the next start)
    sweeper.cancel()
    await jobqueue.queue.stop()


async def _expire_unverified() -> None:
    """Delete sign-ups nobody confirmed in time (see ``email_verification.purge_unverified``)."""
    if database.AsyncSessionLocal is None:
        return
    async with database.AsyncSessionLocal() as db:
        if removed := await email_verification.purge_unverified(db):
            logger.info("Removed %d unverified account(s) past their deadline", removed)


async def _sweep_loop() -> None:
    """Delete jobs whose retention has run out, every ``VTT_SWEEP_INTERVAL_SECONDS`` (default 300)."""
    interval = max(1.0, retention.float_env("VTT_SWEEP_INTERVAL_SECONDS", 300.0))
    while True:
        try:
            removed = await transcription.sweep_expired()
            if removed:
                logger.info("Retention sweep removed %d job(s)", len(removed))
            orphans = await transcription.sweep_orphans()
            if orphans:
                logger.info("Orphan sweep removed %d leftover folder(s)", len(orphans))
            await _expire_unverified()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Retention sweep failed")
        await asyncio.sleep(interval)


app = FastAPI(
    title="vtt-transcribe API",
    version=__version__,
    description="REST API for transcribing audio and video files using OpenAI Whisper",
    lifespan=lifespan,
)

# Upload bodies (every route with an UploadFile) over MAX_UPLOAD_SIZE, and every other POST/PUT/PATCH body over
# VTT_MAX_BODY_SIZE, are refused before they are parsed or spooled to disk (and before auth runs).
app.add_middleware(BodySizeLimit, limit=lambda: transcription.MAX_FILE_SIZE)

# Session middleware for OAuth state management (CSRF protection)
# Generate secure secret with: python -c "import secrets; print(secrets.token_hex(32))"
session_secret = os.getenv("SESSION_SECRET")
if not session_secret:
    session_secret = os.urandom(32).hex()
    logger.warning(
        "SESSION_SECRET not set - using random fallback. "
        "All sessions will be invalidated on restart. "
        "Set SESSION_SECRET environment variable in production."
    )

# Detect if we're in production (HTTPS should be enforced)
environment = os.getenv("ENVIRONMENT", "development").lower()
https_only = environment == "production"

app.add_middleware(
    SessionMiddleware,
    secret_key=session_secret,
    session_cookie="vtt_session",
    max_age=3600,  # 1 hour
    same_site="lax",
    https_only=https_only,
)

# Cross-origin access is off unless CORS_ORIGINS lists origins (the web UI is served from the API's own origin).
configure_cors(app, os.getenv("CORS_ORIGINS"))

# Public routes
app.include_router(health.router)
app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(admin_tiers.router)

# OAuth routes (optional - only if dependencies installed)
if OAUTH_AVAILABLE and oauth is not None:
    app.include_router(oauth.router)
    logger.info("OAuth routes registered (authlib/httpx available)")
else:
    logger.warning("OAuth routes not available (authlib/httpx not installed)")

# API routes (authentication handled per-endpoint via dependencies)
app.include_router(api_keys.router)
app.include_router(tokens.router)
app.include_router(jobs.router)
app.include_router(transcription.router)
app.include_router(speakers.router)
app.include_router(speakers.clip_router)
app.include_router(transcription.download_router)
app.include_router(tickets.router)
app.include_router(profile.router)
app.include_router(websockets.router)


# The web UI is served from the same process when a built copy is available: ``VTT_STATIC_DIR`` if set (an empty value
# switches the UI off), otherwise the copy packaged inside the wheel (``vtt_server/static``). With neither, the API runs
# alone and the frontend ships as its own nginx image.
_PACKAGED_UI = Path(__file__).parent / "static"


def _ui_dir() -> Path | None:
    configured = os.getenv("VTT_STATIC_DIR")
    if configured is not None:
        return Path(configured) if configured and Path(configured).is_dir() else None
    return _PACKAGED_UI if (_PACKAGED_UI / "index.html").is_file() else None


_static_dir = _ui_dir()
_serve_ui = _static_dir is not None


@app.get("/" if not _serve_ui else "/api-info")
async def root() -> dict[str, Any]:
    """Root endpoint with welcome message."""
    return {
        "message": "Welcome to vtt-transcribe API",
        "version": __version__,
        "docs": "/docs",
        "websocket": "/ws/jobs/{job_id}",
    }


EDGE_BANNER_TEXT = "Test environment: test data only. Anything you upload may be deleted."
_EDGE_BANNER_HTML = (
    '<div role="status" id="edge-banner" style="background:#b45309;color:#fff;padding:.5rem 1rem;'
    f'text-align:center;font:600 14px/1.4 system-ui,sans-serif">{EDGE_BANNER_TEXT}</div>'
)


def _with_edge_banner(html: str) -> str:
    """Put the test-data banner right after ``<body>``, in the HTML itself so it shows before sign-in and without JS."""
    marker = html.find("<body")
    if marker == -1:
        return _EDGE_BANNER_HTML + html
    insert_at = html.index(">", marker) + 1
    return html[:insert_at] + _EDGE_BANNER_HTML + html[insert_at:]


if _serve_ui:

    class _UiFiles(StaticFiles):
        """The built UI; on an edge (``ENVIRONMENT=staging``) server every HTML page gets the test-data banner."""

        async def get_response(self, path, scope):
            response = await super().get_response(path, scope)
            if environment == "staging" and getattr(response, "path", "").endswith(".html"):
                html = await asyncio.to_thread(Path(response.path).read_text, encoding="utf-8")
                return HTMLResponse(_with_edge_banner(html))
            return response

    # Registered last so every API / websocket route above takes precedence.
    app.mount("/", _UiFiles(directory=str(_static_dir), html=True), name="ui")
