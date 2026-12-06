"""Access control for the job endpoints: ownership, per-user capacity and rate limiting."""

import os
import time
from collections import defaultdict, deque
from typing import Any

from fastapi import Depends, HTTPException, Request, status

from vtt_server import retention
from vtt_server.auth import (
    get_clip_user,
    get_current_active_user,
    get_current_active_user_header_or_query,
    get_download_user,
)
from vtt_server.jobqueue import ACTIVE
from vtt_server.models import User


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _jobs() -> dict[str, dict[str, Any]]:
    from vtt_server.routes.transcription import jobs

    return jobs


def storage_cap(user: User) -> int | None:
    """The user's storage allowance in bytes, from their tier; ``None`` means no limit.

    A tier's ``storage_bytes`` of NULL follows ``VTT_USER_STORAGE_QUOTA_BYTES`` (unset or 0: no limit), so the default
    tier keeps the old global setting; 0 on a tier is an explicit "no limit", whatever the platform sets.
    """
    stored = user.tier.storage_bytes if user.tier is not None else None
    cap = _int_env("VTT_USER_STORAGE_QUOTA_BYTES", 0) if stored is None else stored
    return cap if cap > 0 else None


def buffer_cap(user: User) -> int | None:
    """The user's rolling upload buffer in bytes: ``VTT_UPLOAD_BUFFER_BYTES`` (default 1 GiB) or their tier's
    ``buffer_bytes`` when set, whichever is smaller. ``None`` means no limit: the platform setting is 0 and the tier sets none.

    The buffer holds recordings that are queued or processing plus retained outputs (see :mod:`vtt_server.usage`).
    """
    tier = user.tier.buffer_bytes if user.tier is not None else None
    limits = [limit for limit in (_int_env("VTT_UPLOAD_BUFFER_BYTES", 1024**3), tier) if limit and limit > 0]
    return min(limits) if limits else None


def policy_or_422(mode: str | None, days: int | None) -> dict[str, Any]:
    """A validated retention policy (see :func:`vtt_server.retention.normalize`); an invalid one is a 422."""
    try:
        return retention.normalize(mode, days)
    except retention.RetentionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


# Internals that are bulky, secret or not JSON-serialisable; speaker data has its own endpoints.
_HIDDEN = {
    "progress_updates", "segments", "speaker_names", "translations", "diarizations", "dia_seq", "schema",
    "audio_path", "raw_transcript", "user_id", "secret", "queue_seq", "cancel_requested",
}  # fmt: skip


def public_view(job: dict[str, Any]) -> dict[str, Any]:
    """A job as the API shows it: status, step, progress, queue position and expiry, without internals or the result text."""
    from vtt_server.jobqueue import queue_position

    view = {k: v for k, v in job.items() if k not in _HIDDEN}
    view["queue_position"] = queue_position(_jobs(), job)
    view.setdefault("step", None)
    view.setdefault("progress", None)
    view.setdefault("expires_at", None)
    return view


def may_access(job: dict[str, Any], user: User) -> bool:
    """Owners and administrators may see a job. Jobs with no recorded owner are administrator-only."""
    return bool(user.is_superuser or (job.get("user_id") is not None and job.get("user_id") == user.id))


def _owned(job_id: str, user: User) -> dict[str, Any]:
    job = _jobs().get(job_id)
    if job is None or not may_access(job, user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return job


async def owned_job(
    job_id: str,
    user: User = Depends(get_current_active_user_header_or_query),
) -> dict[str, Any]:
    """The job, if it exists and belongs to the caller. Others get 404 so job ids cannot be probed."""
    return _owned(job_id, user)


async def owned_job_for_clip(job_id: str, user: User = Depends(get_clip_user)) -> dict[str, Any]:
    """:func:`owned_job` for the speaker clip, which an <audio src> may fetch with a clip ticket instead of a header."""
    return _owned(job_id, user)


async def owned_job_for_download(job_id: str, user: User = Depends(get_download_user)) -> dict[str, Any]:
    """:func:`owned_job` for a download, which a plain link may fetch with a download ticket instead of a header."""
    return _owned(job_id, user)


def check_capacity(user: User) -> None:
    """Refuse a new job when this user, or the whole server, already has too many running.

    "Active" means queued or running. Limits come from ``VTT_MAX_ACTIVE_JOBS_PER_USER`` (default 10) and
    ``VTT_MAX_ACTIVE_JOBS`` (default 50); 0 disables.
    """
    per_user = _int_env("VTT_MAX_ACTIVE_JOBS_PER_USER", 10)
    total = _int_env("VTT_MAX_ACTIVE_JOBS", 50)
    if not per_user and not total:
        return
    active = [j for j in _jobs().values() if isinstance(j, dict) and j.get("status") in ACTIVE]
    if per_user and sum(1 for j in active if j.get("user_id") == user.id) >= per_user:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="You have too many jobs queued. Wait for some to finish before adding more.",
        )
    if total and len(active) >= total:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The server is busy. Try again in a few minutes.",
            headers={"Retry-After": "60"},
        )


def client_address(request: Request) -> str:
    """The client's address as the server sees it (behind a proxy, only if uvicorn trusts it: see FORWARDED_ALLOW_IPS)."""
    return request.client.host if request.client else "unknown"


class RateLimiter:
    """In-memory sliding-window limiter keyed by client address (use as a route dependency).

    ``limit_env`` names an environment variable holding the allowed hits per window; ``0`` disables the limit.
    """

    def __init__(self, limit_env: str, default_limit: int, window_seconds: int) -> None:
        self.limit_env = limit_env
        self.default_limit = default_limit
        self.window = window_seconds
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        """Raise 429 when ``key`` has used up its hits in the window (record one with ``hit``)."""
        limit = _int_env(self.limit_env, self.default_limit)
        window = self.hits.get(key)
        if limit <= 0 or not window:
            return
        now = time.monotonic()
        while window and now - window[0] > self.window:
            window.popleft()
        if len(window) >= limit:
            retry = max(1, int(self.window - (now - window[0])))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many attempts. Try again later.",
                headers={"Retry-After": str(retry)},
            )

    def hit(self, key: str) -> None:
        """Record one attempt for ``key`` (not when the limit is off)."""
        if _int_env(self.limit_env, self.default_limit) <= 0:
            return
        now = time.monotonic()
        self.hits[key].append(now)
        if len(self.hits) > 10_000:  # bound memory under a spray of addresses or usernames
            for stale in [k for k, v in self.hits.items() if not v or now - v[-1] > self.window]:
                del self.hits[stale]

    def reset(self, key: str) -> None:
        """Forget ``key``'s attempts (after a success)."""
        self.hits.pop(key, None)

    def consume(self, key: str) -> None:
        """Refuse with 429 when ``key`` is over its limit, otherwise count one attempt."""
        self.check(key)
        self.hit(key)

    def allow(self, key: str) -> bool:
        """Like :meth:`consume` but answers instead of raising: False when ``key`` is over its limit."""
        try:
            self.consume(key)
        except HTTPException:
            return False
        return True

    def __call__(self, request: Request) -> None:
        self.consume(client_address(request))


job_address_limiter = RateLimiter("VTT_JOB_ADDRESS_RATE_LIMIT", 60, 3600)
job_user_limiter = RateLimiter("VTT_JOB_RATE_LIMIT", 30, 3600)


def limit_job_submission(request: Request, user: User = Depends(get_current_active_user)) -> None:
    """Route dependency: cap submissions per client address and per account (``VTT_JOB_ADDRESS_RATE_LIMIT`` 60 and
    ``VTT_JOB_RATE_LIMIT`` 30 per hour; 0 disables). Every attempt counts, whether or not the job is accepted."""
    job_address_limiter.consume(client_address(request))
    job_user_limiter.consume(str(user.id))


def registration_open() -> bool:
    """New sign-ups are allowed unless ``VTT_ALLOW_REGISTRATION`` is 0/false/no/off."""
    return os.getenv("VTT_ALLOW_REGISTRATION", "true").strip().lower() not in {"0", "false", "no", "off"}
