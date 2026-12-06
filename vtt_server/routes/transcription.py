"""Transcription API endpoints."""

import asyncio
import json
import os
import re
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from vtt_transcribe import speakers
from vtt_transcribe.logging_config import get_logger
from vtt_transcribe.transcriber import VideoTranscriber
from vtt_transcribe.translator import AudioTranslator

from vtt_server import duration, mailer, media, retention, usage, versions
from vtt_server.access import (
    buffer_cap,
    check_capacity,
    limit_job_submission,
    owned_job,
    owned_job_for_download,
    policy_or_422,
    public_view,
    storage_cap,
)
from vtt_server.auth import get_current_active_user
from vtt_server.engines import (
    EngineUnavailableError,
    build_diarizer,
    engine_info,
    make_local_transcriber,
    make_local_translate_fn,
    translation_languages,
    validate_engine,
)
from vtt_server.errors import friendly_error
from vtt_server.jobqueue import (
    ACTIVE,
    JobCancelled,
    attach_progress,
    checkpoint,
    next_seq,
    progress_callback,
    queue,
    set_step,
    with_progress,
)
from vtt_server.jobqueue import queue as job_queue  # noqa: F401
from vtt_server.jobstore import store
from vtt_server.models import MAX_FILENAME_LENGTH, User
from vtt_server.upload_limit import positive_int_env

# Every /api route needs a signed-in, active user; job routes additionally require owning the job (see access.owned_job).
router = APIRouter(prefix="/api", tags=["transcription"], dependencies=[Depends(get_current_active_user)])
# A download is a plain link, which cannot send a header, so it also takes a download ticket (see vtt_server.tickets).
download_router = APIRouter(prefix="/api", tags=["transcription"])
logger = get_logger(__name__)

# Jobs dictionary now includes progress_updates queue for each job
jobs: dict[str, dict[str, Any]] = {}


def _emit_progress(job_id: str, message: str, progress_type: str = "info") -> None:
    """Emit a progress update for a job.

    Args:
        job_id: Job identifier
        message: Progress message
        progress_type: Type of progress update (info, chunk, diarization, language, translation)
    """
    if job_id in jobs and "progress_updates" in jobs[job_id]:
        update = {
            "type": progress_type,
            "message": message,
            "timestamp": time.time(),
        }
        try:
            jobs[job_id]["progress_updates"].put_nowait(update)
        except asyncio.QueueFull:
            # Log but don't fail if queue is full - oldest events will be consumed first
            logger.warning(
                "Progress queue full for job - dropping event",
                extra={"job_id": job_id, "progress_message": message, "progress_type": progress_type},
            )
        except Exception as exc:
            # Log but don't fail if progress update cannot be enqueued for other reasons
            logger.warning(
                "Failed to enqueue progress update for job",
                extra={
                    "job_id": job_id,
                    "progress_message": message,
                    "error": repr(exc),
                },
            )


# Largest accepted upload (MAX_UPLOAD_SIZE, bytes). Default 4 GiB: video files are big. Uploads are streamed to disk in
# chunks, never held in memory, so the limit is about disk space and what you are willing to host.
DEFAULT_MAX_UPLOAD = 4 * 1024**3


def _configured_max_upload() -> int:
    return positive_int_env("MAX_UPLOAD_SIZE", DEFAULT_MAX_UPLOAD)


MAX_FILE_SIZE = _configured_max_upload()
UPLOAD_CHUNK = 1024 * 1024


def _size_label(size: int) -> str:
    return f"{size / 1024**3:.1f} GB" if size >= 1024**3 else f"{size // (1024 * 1024)} MB"


def _too_large(size_so_far: int) -> HTTPException:
    limit = MAX_FILE_SIZE
    return HTTPException(
        status_code=413,
        detail=f"File too large (over {size_so_far} bytes). Maximum size: {limit} bytes ({_size_label(limit)})",
    )


# Maximum progress queue size (to prevent unbounded memory growth)
# A typical transcription job emits ~10-20 progress events, so 100 is generous
MAX_PROGRESS_QUEUE_SIZE = 100

# Upper bound for an explicit speaker count
MAX_SPEAKERS = 12

# Supported file extensions
SUPPORTED_EXTENSIONS = {".mp3", ".mp4", ".wav", ".m4a", ".ogg", ".mpeg", ".mpga", ".webm"}


def _job_dir(job_id: str) -> Path:
    """Directory holding a job's uploaded audio (kept so speaker sample clips and re-diarization work)."""
    return media.data_root() / job_id


def _input_path(job_id: str, extension: str) -> Path:
    """Where a job's upload is written (``<job folder>/input<ext>``), with its folder created."""
    directory = _job_dir(job_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory / f"input{extension.lower()}"


def _save_audio(job_id: str, content: bytes, filename: str) -> Path:
    path = _input_path(job_id, Path(filename).suffix)
    path.write_bytes(content)
    jobs[job_id]["audio_path"] = str(path)
    return path


async def _audio_for(job: dict[str, Any], content: bytes | None, filename: str) -> Path:
    """The job's audio as a local file: save the upload when given (direct calls), else what the queue stored at
    submission (fetched back into the cache when the media store keeps it elsewhere)."""
    if content is not None:
        path = _save_audio(job["job_id"], content, filename)
        await asyncio.to_thread(media.current().commit, job)
        return path
    return await asyncio.to_thread(media.current().local_path, job)


def purge_job(job_id: str) -> None:
    """Delete a job's stored audio (local folder, or S3 objects and cache), then forget it in memory.

    The media goes first: if the store cannot be reached the error propagates and the job is still there to retry.
    """
    owner = (jobs.get(job_id) or {}).get("user_id")
    media.current().delete_job({"job_id": job_id, "user_id": owner})
    jobs.pop(job_id, None)


def purge_user_jobs(user_id: int) -> None:
    """Forget all of a user's jobs in memory and in the media store (account deletion), including stored files no
    job points at. Running jobs are told to stop."""
    for job_id, job in list(jobs.items()):
        if job.get("user_id") == user_id:
            job["cancel_requested"] = True
            purge_job(job_id)
    media.current().delete_user(user_id)


async def remove_job(job_id: str) -> None:
    """Delete a job everywhere: memory, audio on disk, and its database row."""
    await asyncio.to_thread(purge_job, job_id)
    await store.remove(job_id)


async def persist(job_id: str) -> None:
    """Write a job's current state through to the database (best effort)."""
    job = jobs.get(job_id)
    if job is not None:  # a job deleted meanwhile must not be written back
        await store.save(job)


def _now_iso() -> str:
    return retention.utcnow().isoformat()


async def resolve_openai_key(user_id: int | None, explicit: str | None) -> str | None:
    """The request's key if given, else the user's stored OpenAI key (profile), else ``None``."""
    if explicit or user_id is None:
        return explicit
    from vtt_server.routes.api_keys import lookup_user_key

    return await lookup_user_key(user_id, "openai")


async def sweep_expired(now: Any = None) -> list[str]:
    """Delete every job whose retention has run out (called by the background sweeper)."""
    return await retention.sweep(jobs, remove_job, now)


def _orphan_grace() -> timedelta:
    """How old a folder with no job must be before it is swept (``VTT_ORPHAN_GRACE_MINUTES``, default 60)."""
    return timedelta(minutes=max(0.0, retention.float_env("VTT_ORPHAN_GRACE_MINUTES", 60.0)))


async def sweep_orphans(now: Any = None) -> list[str]:
    """Delete stored audio no job points at (a crash between saving the audio and the row), once older than the grace,
    and trim the cache of jobs that are not queued or running (S3 mode). Returns the orphaned job ids.

    Audio is an orphan only if its job is in neither the database nor memory; if the database cannot be read, nothing
    is deleted. The grace period (``VTT_ORPHAN_GRACE_MINUTES``, default 60) keeps uploads still in progress safe.
    """
    now = now or retention.utcnow()
    cutoff = (now - _orphan_grace()).timestamp()
    try:
        known = await store.job_ids() | set(jobs)
    except Exception:
        # Memory alone is not enough: after a boot with the database down it is empty while the audio is real.
        logger.warning("Orphan sweep skipped: the job store could not be read", exc_info=True)
        return []
    media_store = media.current()
    removed = await asyncio.to_thread(media_store.sweep_orphans, cutoff, known)
    active = {job_id for job_id, job in jobs.items() if job.get("status") in ACTIVE}
    await asyncio.to_thread(media_store.trim_cache, cutoff, active)
    return removed


def _check_engine(engine: str, api_key: str | None) -> None:
    try:
        validate_engine(engine, api_key)
    except EngineUnavailableError as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422 if "api_key" in str(exc) else 400, detail=str(exc)) from exc


def _require_filename(file: UploadFile) -> None:
    """Refuse (422) an upload with no file name, or one too long for the database column (PostgreSQL would 500)."""
    if not file.filename:
        logger.warning("Job creation failed: missing filename")
        raise HTTPException(status_code=422, detail="File must have a filename")
    if len(file.filename) > MAX_FILENAME_LENGTH:
        logger.warning("Job creation failed: filename too long", extra={"length": len(file.filename)})
        raise HTTPException(
            status_code=422,
            detail=(
                f"The file name is {len(file.filename)} characters long; the limit is {MAX_FILENAME_LENGTH}. Rename the file."
            ),
        )


def validate_num_speakers(num_speakers: int | None) -> None:
    if num_speakers is not None and not 1 <= num_speakers <= MAX_SPEAKERS:
        raise HTTPException(status_code=422, detail=f"num_speakers must be between 1 and {MAX_SPEAKERS}")


@router.get("/engines")
async def list_engines() -> dict[str, Any]:
    """Selectable transcription engines (drives the frontend's engine picker)."""
    return {
        "engines": engine_info(),
        "max_speakers": MAX_SPEAKERS,
        "languages": translation_languages(),
        "max_upload_bytes": MAX_FILE_SIZE,
    }


def _retention_fields(user: User, mode: str | None, days: int | None) -> dict[str, Any]:
    """The retention entries of a new job: the policy in force, and what the submitter chose (``None`` if nothing)."""
    try:
        policy = retention.resolve_for(user, mode, days)
    except retention.RetentionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "retention_mode": policy["mode"],
        "retention_days": policy["days"],
        "chosen_retention": [mode, days] if mode else None,
    }


async def reapply_retention(user: User) -> None:
    """Recompute the retention of all the user's jobs after their tier or override changed.

    A job keeps the retention its owner chose (``chosen_retention``) unless an override beats it; any other job follows
    the user's default, tier and platform. Jobs from before ``chosen_retention`` existed count as chosen as they stand.
    """
    for job in [j for j in jobs.values() if j.get("user_id") == user.id]:
        if "chosen_retention" not in job:
            job["chosen_retention"] = [job.get("retention_mode"), job.get("retention_days")]
        mode, days = job["chosen_retention"] or (None, None)
        try:
            policy = retention.resolve_for(user, mode, days)
        except retention.RetentionError:
            continue
        job.update(retention_mode=policy["mode"], retention_days=policy["days"])
        retention.apply_expiry(job)
        await store.save(job)


def _supported_extension(filename: str | None) -> str:
    """The lower-cased extension of an uploaded file's name; refuses (400) anything not in ``SUPPORTED_EXTENSIONS``."""
    file_ext = Path(filename or "").suffix.lower()
    if file_ext not in SUPPORTED_EXTENSIONS:
        logger.warning("Upload refused: unsupported file type", extra={"file_name": filename, "extension": file_ext})
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type: {file_ext}. Supported types: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
        )
    return file_ext


class _OverQuota(Exception):  # noqa: N818
    """An upload passed what is left of the user's storage cap."""


def _over_quota(used: int, cap: int) -> HTTPException:
    return HTTPException(
        status_code=413,
        detail=(
            f"Storage limit reached: you are using {_size_label(used)} of {_size_label(cap)} ({used} of {cap} bytes). "
            "Delete finished jobs to free space."
        ),
    )


def _over_buffer(used: int, cap: int) -> HTTPException:
    free = max(0, cap - used)
    return HTTPException(
        status_code=413,
        detail=(
            f"Upload buffer full: {_size_label(free)} free of {_size_label(cap)} ({free} of {cap} bytes). "
            "It holds your queued and processing recordings and your retained results; capacity refills as jobs finish "
            "and as results expire or are deleted."
        ),
    )


async def _copy_upload(file: UploadFile, path: Path, quota_left: int | None = None) -> int:
    """Stream an upload to ``path`` in chunks (never all in memory), refusing it as soon as it passes a limit.

    The limits are the per-file size and, when set, ``quota_left`` (what is left of the user's storage cap and upload buffer).
    """
    size = 0
    with path.open("wb") as out:
        while chunk := await file.read(UPLOAD_CHUNK):
            size += len(chunk)
            if size > MAX_FILE_SIZE:
                logger.warning("Upload refused: file too large", extra={"file_name": file.filename, "size": size})
                raise _too_large(size)
            if quota_left is not None and size > quota_left:
                logger.warning("Upload refused: storage cap", extra={"file_name": file.filename, "size": size})
                raise _OverQuota
            await asyncio.to_thread(out.write, chunk)
    return size


def _minutes(seconds: float) -> str:
    return f"{round(seconds / 60, 1):g} minutes"


async def _probe_upload(path: Path) -> duration.MediaInfo | None:
    """The one ffmpeg probe of an upload; a hung probe refuses it (422)."""
    try:
        return await asyncio.to_thread(duration.probe, path)
    except duration.ProbeTimeoutError:
        raise HTTPException(
            status_code=422, detail="Could not read the length of the audio in time. Try another file."
        ) from None


def _check_media(info: duration.MediaInfo | None) -> None:
    """Refuse (422) a file that is not audio or video, or has no audio stream. Unknown (no ffmpeg) is let through."""
    if info is None:
        return
    if not info.is_media:
        raise HTTPException(
            status_code=422, detail="This file is not recognised as audio or video, whatever its name says. Try another file."
        )
    if not info.has_audio:
        raise HTTPException(status_code=422, detail="This file has no audio track to transcribe. Try another file.")


def _check_local_length(info: duration.MediaInfo | None) -> None:
    """Refuse audio too long for the box's memory (see :func:`vtt_server.duration.local_max_seconds`)."""
    limit = duration.local_max_seconds()
    length = info.seconds if info else None
    if limit and length is not None and length > limit:
        raise HTTPException(
            status_code=413,
            detail=(
                f"This recording is {_minutes(length)} long, but this server's local engine accepts up to {_minutes(limit)} "
                "(longer files need more memory than it has). Use the OpenAI engine, or split the file."
            ),
        )


async def _upload_room(user: User) -> tuple[int | None, Callable[[], HTTPException] | None]:
    """How many more bytes the user may upload, and the refusal to give when it runs out.

    The tighter of what is left under the storage cap and under the upload buffer applies; ``(None, None)`` when the
    user has neither limit (nothing is measured then).
    """
    cap, buffer = storage_cap(user), buffer_cap(user)
    if cap is None and buffer is None:
        return None, None
    used = await usage.of_user(user.id)
    rooms: list[tuple[int, Callable[[], HTTPException]]] = []
    if cap is not None:
        rooms.append((max(0, cap - used.audio), lambda: _over_quota(used.audio, cap)))
    if buffer is not None:
        rooms.append((max(0, buffer - used.buffered), lambda: _over_buffer(used.buffered, buffer)))
    return min(rooms, key=lambda room: room[0])


async def _store_upload(file: UploadFile, job: dict[str, Any], user: User) -> int:
    """Validate the type, then stream the upload to the job's folder in chunks, enforcing the size limit as it goes.

    Sets ``job["audio_path"]`` and returns the size in bytes. A refused or failed upload leaves nothing behind.
    """
    path = _input_path(job["job_id"], _supported_extension(file.filename))
    directory = path.parent
    left, refusal = await _upload_room(user)
    try:
        size = await _copy_upload(file, path, left)
        if size == 0:
            raise HTTPException(status_code=422, detail="The uploaded file is empty")
        info = await _probe_upload(path)  # the only ffmpeg call: the media check and the length check share it
        _check_media(info)
        if job.get("engine") == "local" or job.get("diarize_only"):  # these run on the box
            _check_local_length(info)
        job["audio_path"] = str(path)
        await asyncio.to_thread(media.current().commit, job)  # S3: in the bucket before the job is queued
    except BaseException as exc:
        job.pop("audio_path", None)
        shutil.rmtree(directory, ignore_errors=True)
        if isinstance(exc, _OverQuota) and refusal is not None:
            raise refusal() from None
        raise
    return size


async def _enqueue(job: dict[str, Any], size: int) -> dict[str, str]:
    """Record the (already stored) upload as a pending job and wake the worker. Nothing runs here: jobs run one by one."""
    job_id = job["job_id"]
    job.update(
        status="pending",
        step="queued",
        progress=0.0,
        message="Waiting in the queue",
        created_at=_now_iso(),
        queue_seq=next_seq(),
        file_size=size,
        progress_updates=asyncio.Queue(maxsize=MAX_PROGRESS_QUEUE_SIZE),  # live events for the job's websocket
    )
    jobs[job_id] = job
    try:
        await store.save(job)
    except BaseException:
        jobs.pop(job_id, None)
        await asyncio.to_thread(media.current().delete_job, job)  # S3: the upload is already in the bucket
        raise
    queue.ensure_running()
    return {"job_id": job_id, "status": "pending", "message": "Job queued"}


@router.post("/transcribe")
async def create_transcription_job(
    file: UploadFile = File(...),
    api_key: str | None = Form(None),
    diarize: bool = Form(False),  # noqa: FBT001, FBT003
    translate_to: str | None = Form(None),
    engine: str = Form("openai"),
    num_speakers: int | None = Form(None),
    retention_mode: str | None = Form(None, description="keep | delete | hold (default: your profile, then the platform)"),
    retention_days: int | None = Form(None, description="days to hold when retention_mode=hold"),
    user: User = Depends(get_current_active_user),
    _limit: None = Depends(limit_job_submission),
) -> dict[str, str]:
    """Queue a transcription job (it runs after the jobs ahead of it; see ``GET /api/jobs``).

    Args:
        file: Audio or video file
        api_key: OpenAI API key for ``engine=openai``; when omitted the key saved in the user's profile is used
        diarize: Enable speaker diarization
        translate_to: Optional target language for translation (e.g., "Spanish", "French")
        engine: ``openai`` or ``local``
        num_speakers: Known speaker count; detected automatically when omitted
        retention_mode / retention_days: how long to keep the result (see :mod:`vtt_server.retention`)

    Returns:
        Job ID and status
    """
    logger.info("Creating transcription job", extra={"file_name": file.filename, "diarize": diarize, "engine": engine})

    _require_filename(file)

    check_capacity(user)
    stored_key = await resolve_openai_key(user.id, api_key) if engine == "openai" else api_key
    _check_engine(engine, stored_key)
    validate_num_speakers(num_speakers)
    retention_fields = _retention_fields(user, retention_mode, retention_days)

    job: dict[str, Any] = {
        "job_id": str(uuid.uuid4()),
        "user_id": user.id,
        "filename": file.filename,
        "engine": engine,
        "diarize": diarize,
        "num_speakers": num_speakers if diarize else None,
        "translate_to": translate_to,
        **retention_fields,
    }
    if api_key:  # a key typed into the request is kept (encrypted) only until this job ends
        from vtt_server.routes.api_keys import encrypt_key

        job["secret"] = encrypt_key(api_key)
    size = await _store_upload(file, job, user)
    logger.info("Transcription job queued", extra={"job_id": job["job_id"], "file_name": file.filename})
    return await _enqueue(job, size)


@router.get("/jobs")
async def list_jobs(
    user: User = Depends(get_current_active_user),
    all_users: bool = Query(False, alias="all", description="Administrators: include every user's jobs"),  # noqa: FBT001, FBT003
) -> dict[str, Any]:
    """The caller's jobs, newest first, with queue position, progress and expiry. Used by the Jobs page."""
    mine = [j for j in jobs.values() if (user.is_superuser and all_users) or j.get("user_id") == user.id]
    mine.sort(key=lambda j: j.get("created_at") or "", reverse=True)
    return {
        "jobs": [public_view(j) for j in mine],
        "queue_length": sum(1 for j in jobs.values() if j.get("status") == "pending"),
        "running": queue.current,
    }


class RetentionBody(BaseModel):
    """Change how long a job is kept."""

    mode: str
    days: int | None = None


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job: dict[str, Any] = Depends(owned_job)) -> dict[str, Any]:
    """Cancel a waiting job immediately, or ask a running one to stop at its next checkpoint."""
    if job.get("status") not in ACTIVE:
        raise HTTPException(status_code=409, detail=f"Job already {job.get('status')}")
    queue.cancel(job)
    await store.save(job)
    return public_view(job)


@router.put("/jobs/{job_id}/retention")
async def set_job_retention(
    body: RetentionBody, job: dict[str, Any] = Depends(owned_job), user: User = Depends(get_current_active_user)
) -> dict[str, Any]:
    """Change a job's retention (keep / delete / hold N days); ``expires_at`` is recalculated.

    Refused (409) while an administrator's retention override is set on the account: it decides for every job.
    """
    if user.override_retention_mode is not None:
        raise HTTPException(status_code=409, detail="An administrator sets how long your jobs are kept")
    policy = policy_or_422(body.mode, body.days)
    job.update(retention_mode=policy["mode"], retention_days=policy["days"], chosen_retention=[body.mode, body.days])
    retention.apply_expiry(job)
    await store.save(job)
    return public_view(job)


@router.get("/jobs/{job_id}")
async def get_job_status(job: dict[str, Any] = Depends(owned_job)) -> dict[str, Any]:
    """Get status of a transcription job."""
    return public_view(job)


@router.delete("/jobs/{job_id}", status_code=204)
async def delete_job(job: dict[str, Any] = Depends(owned_job)) -> None:
    """Delete a job, its results and its stored audio (a running job is cancelled first)."""
    if job.get("status") == "processing":
        raise HTTPException(status_code=409, detail="The job is running: cancel it first, then delete it")
    await remove_job(job["job_id"])


@router.post("/detect-language")
async def detect_language(
    file: UploadFile = File(...),
    api_key: str = Form(...),
    _limit: None = Depends(limit_job_submission),
) -> dict[str, str]:
    """Detect language of audio file.

    Args:
        file: Audio or video file
        api_key: OpenAI API key

    Returns:
        Detected language code and original filename
    """
    _require_filename(file)

    file_ext = _supported_extension(file.filename)

    handle, name = tempfile.mkstemp(suffix=file_ext)
    os.close(handle)
    tmp_path = Path(name)
    try:
        await _copy_upload(file, tmp_path)  # a too-large file is refused here, with its own 413
        try:
            transcriber = VideoTranscriber(api_key)
            language_code = await asyncio.to_thread(transcriber.detect_language, tmp_path)
            return {
                "language_code": language_code,
                "filename": file.filename,
            }
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Language detection failed: {e!s}") from e
    finally:
        await asyncio.to_thread(tmp_path.unlink, missing_ok=True)


@router.post("/translate")
async def translate_transcript(
    transcript: str = Form(...),
    target_language: str = Form(...),
    api_key: str = Form(...),
    preserve_timestamps: bool = Form(True),  # noqa: FBT001, FBT003
    _limit: None = Depends(limit_job_submission),
) -> dict[str, str]:
    """Translate a transcript to target language.

    Args:
        transcript: Original transcript text
        target_language: Target language name (e.g., "Spanish", "French")
        api_key: OpenAI API key
        preserve_timestamps: If True, preserve timestamp format in output

    Returns:
        Translated transcript
    """
    try:
        translator = AudioTranslator(api_key)
        translated = await asyncio.to_thread(
            translator.translate_transcript, transcript, target_language, preserve_timestamps=preserve_timestamps
        )

        return {
            "original": transcript,
            "translated": translated,
            "target_language": target_language,
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Translation failed: {e!s}") from e


@router.post("/diarize")
async def create_diarization_job(
    file: UploadFile = File(...),
    num_speakers: int | None = Form(None),
    retention_mode: str | None = Form(None),
    retention_days: int | None = Form(None),
    user: User = Depends(get_current_active_user),
    _limit: None = Depends(limit_job_submission),
) -> dict[str, str]:
    """Queue a diarization-only job (who speaks when; no transcript, no API key).

    Args:
        file: Audio or video file
        num_speakers: Known speaker count; detected automatically when omitted
        retention_mode / retention_days: how long to keep the result

    Returns:
        Job ID and status
    """
    _require_filename(file)

    check_capacity(user)
    validate_num_speakers(num_speakers)
    retention_fields = _retention_fields(user, retention_mode, retention_days)
    job: dict[str, Any] = {
        "job_id": str(uuid.uuid4()),
        "user_id": user.id,
        "filename": file.filename,
        "diarize_only": True,
        "num_speakers": num_speakers,
        **retention_fields,
    }
    size = await _store_upload(file, job, user)
    result = await _enqueue(job, size)
    result["message"] = "Diarization job queued"
    return result


_step_cb = progress_callback


def run_diarizer(
    audio_path: Path, num_speakers: int | None, progress: Callable[[float, str | None], None] | None = None
) -> list[tuple[float, float, str]]:
    """Blocking: run sherpa diarization over a file (call via ``asyncio.to_thread``)."""
    backend = build_diarizer(num_speakers=num_speakers)
    if progress is not None:
        backend.progress_callback = progress  # core >= 0.6.2: 0.0 at start, 1.0 at finish
    return backend.diarize_audio(audio_path)


async def run_job(job: dict[str, Any]) -> None:
    """Run one queued job to the end (called by the worker, one job at a time)."""
    job_id = job["job_id"]
    job.setdefault("progress_updates", asyncio.Queue(maxsize=MAX_PROGRESS_QUEUE_SIZE))
    job.update(status="processing", step="starting", message="Starting", started_at=_now_iso())
    await persist(job_id)
    if job.get("diarize_only"):
        await _process_diarization(job_id, None, job["filename"], job.get("num_speakers"))
        return
    api_key = None
    if job.get("secret"):
        from vtt_server.routes.api_keys import decrypt_key

        try:
            api_key = decrypt_key(job["secret"])
        except Exception:  # key rotated or corrupt: fall back to the profile key
            logger.warning("Stored job key unreadable", extra={"job_id": job_id})
    await _process_transcription(
        job_id,
        None,
        job["filename"],
        api_key,
        bool(job.get("diarize")),
        job.get("translate_to"),
        engine=job.get("engine") or "openai",
        num_speakers=job.get("num_speakers"),
    )


async def finish_job(job: dict[str, Any], status: str, error: str | None = None) -> None:
    """Common end of a job: final status, timestamps, expiry, secrets dropped, persisted, owner notified."""
    job["status"] = status
    job["step"] = {"completed": "done", "failed": "failed", "cancelled": "cancelled"}[status]
    if status == "completed":
        job["progress"] = 1.0
        job["message"] = "Done"
    if error is not None:
        job["error"] = error
        job["message"] = error
    job["completed_at"] = _now_iso()
    job.pop("secret", None)
    job.pop("cancel_requested", None)
    retention.apply_expiry(job)
    await persist(job["job_id"])
    if job.get("audio_path"):
        try:
            await asyncio.to_thread(media.current().release, job)  # S3: drop the cached copy; local: nothing
        except Exception:
            logger.warning("Could not drop the cached audio", extra={"job_id": job["job_id"]}, exc_info=True)
    if status != "cancelled":
        mailer.notify_job_finished(job)


async def _process_diarization(
    job_id: str,
    content: bytes | None,
    filename: str,
    num_speakers: int | None = None,
) -> None:
    """Process a diarization-only job: who speaks when."""
    job = jobs[job_id]
    try:
        job["status"] = "processing"
        set_step(job, "diarizing", "Identifying speakers")
        _emit_progress(job_id, "Starting diarization", "diarization")
        audio_path = await _audio_for(job, content, filename)

        _emit_progress(job_id, "Processing audio for speaker segments", "diarization")
        turns = await asyncio.to_thread(run_diarizer, audio_path, num_speakers, _step_cb(job, "diarizing"))
        checkpoint(job)

        versions.set_original(job, speakers.turns_to_segments(turns))  # text-less: the turns are the segments
        versions.add_diarization(job, turns, num_speakers, labels=[t[2] for t in turns])
        _emit_progress(job_id, "Diarization complete", "diarization")
        await finish_job(job, "completed")
    except JobCancelled:
        _emit_progress(job_id, "Cancelled", "error")
        await finish_job(job, "cancelled")
    except Exception as e:
        logger.exception("Diarization job failed", extra={"job_id": job_id})
        await _fail_job(job, "Diarization", e)


async def _fail_job(job: dict[str, Any], what: str, exc: Exception) -> None:
    """Fail the job with the safe wording for ``exc`` (the traceback is already in the log), and tell its watchers."""
    reason = friendly_error(exc)
    _emit_progress(job["job_id"], f"{what} failed: {reason}", "error")
    await finish_job(job, "failed", reason)


async def _process_transcription(
    job_id: str,
    content: bytes | None,
    filename: str,
    api_key: str | None,
    diarize: bool = False,  # noqa: FBT001, FBT002
    translate_to: str | None = None,
    *,
    engine: str = "openai",
    num_speakers: int | None = None,
) -> None:
    """Process one transcription job: transcribe -> (diarize) -> (translate).

    ``content`` is the upload when called directly; the queue passes ``None`` because the audio is already stored.
    """
    job = jobs[job_id]
    start_time = time.time()
    logger.info(
        "Starting transcription job processing",
        extra={"job_id": job_id, "file_name": filename, "translate_to": translate_to, "engine": engine},
    )

    try:
        job["status"] = "processing"
        set_step(job, "detecting", "Starting transcription")
        _emit_progress(job_id, "Starting transcription", "info")
        audio_path = await _audio_for(job, content, filename)

        if engine == "openai" and not api_key:
            api_key = await resolve_openai_key(job.get("user_id"), None)  # profile key when the request carried none
        transcriber = make_transcriber(engine, api_key)  # openai or local (core's LocalTranscriber)

        # Detect language before transcription
        set_step(job, "detecting", "Detecting language")
        _emit_progress(job_id, "Detecting language", "language")
        detected_language = await asyncio.to_thread(transcriber.detect_language, audio_path)
        job["detected_language"] = detected_language
        _emit_progress(job_id, f"Detected language: {detected_language}", "language")
        await persist(job_id)

        # Transcribe audio (fine-grained progress when the core reports it, step-level otherwise)
        set_step(job, "transcribing", "Transcribing audio")
        _emit_progress(job_id, "Transcribing audio", "info")
        attach_progress(transcriber, job, "transcribing")  # core >= 0.6.2: per-segment fractions
        result = await asyncio.to_thread(with_progress(transcriber.transcribe, job, "transcribing"), audio_path)
        checkpoint(job)
        _emit_progress(job_id, "Transcription complete", "info")
        job["raw_transcript"] = result

        if diarize:
            set_step(job, "diarizing", "Identifying speakers")
            _emit_progress(job_id, "Identifying speakers", "diarization")
            turns = await asyncio.to_thread(run_diarizer, audio_path, num_speakers, _step_cb(job, "diarizing"))
            checkpoint(job)
            _emit_progress(job_id, "Speaker identification complete", "diarization")

        segments = speakers.parse_transcript(result)
        if segments:
            versions.set_original(job, segments)  # the spoken-language text, kept untouched from here on
            if diarize:
                versions.add_diarization(job, turns, num_speakers)
        else:  # engine returned something unstructured; keep it verbatim
            job["result"] = result

        # If translation requested, translate the transcript
        if translate_to:
            set_step(job, "translating", f"Translating to {translate_to}")
            _emit_progress(job_id, f"Translating to {translate_to}", "translation")
            await translate_job_segments(job, api_key, translate_to, engine=engine)
            checkpoint(job)
            _emit_progress(job_id, f"Translation to {translate_to} complete", "translation")

        _emit_progress(job_id, "Job completed successfully", "info")
        await finish_job(job, "completed")

        logger.info(
            "Transcription job completed successfully",
            extra={
                "job_id": job_id,
                "duration_seconds": round(time.time() - start_time, 2),
                "result_length": len(job.get("result", "")),
            },
        )

    except JobCancelled:
        logger.info("Transcription job cancelled", extra={"job_id": job_id})
        _emit_progress(job_id, "Cancelled", "error")
        await finish_job(job, "cancelled")
    except Exception as e:
        logger.exception(
            "Transcription job failed",
            extra={"job_id": job_id, "duration_seconds": round(time.time() - start_time, 2), "error": str(e)},
        )
        await _fail_job(job, "Transcription", e)


def make_transcriber(engine: str, api_key: str | None) -> Any:
    """The engine object (``detect_language`` / ``transcribe``): OpenAI or core's local faster-whisper."""
    validate_engine(engine, api_key)
    return make_local_transcriber() if engine == "local" else VideoTranscriber(api_key)


def make_translate_fn(
    engine: str,
    api_key: str | None,
    target: str,
    source: str | None,
    progress: Callable[[float, str | None], None] | None = None,
) -> Callable[[str], str]:
    """``transcript -> translated transcript`` (keeps ``[timestamp]`` lines) for the job's engine."""
    validate_engine(engine, api_key)
    if engine == "local":
        return make_local_translate_fn(target, source, progress)
    translator = AudioTranslator(api_key)
    return lambda text: translator.translate_transcript(text, target, preserve_timestamps=True)


def label_transcript(transcript: str, turns: list[tuple[float, float, str]]) -> str:
    """Attach ``SPEAKER_NN:`` labels to a timestamped transcript (core's midpoint matching)."""
    from vtt_transcribe.diarization_common import SpeakerLabeler

    return SpeakerLabeler().apply_speakers_to_transcript(transcript, turns)


async def translate_job_segments(
    job: dict[str, Any], api_key: str | None, target_language: str, *, engine: str | None = None
) -> str:
    """Translate the job's original text and ADD it as a language version (the original and other languages are kept).

    Speakers are not sent to the model (core's ``translate_segments``), so names and diarization versions are unaffected.
    ``engine=local`` translates on-box and needs no key. Returns the language key the version is stored under.
    """
    engine = engine or job.get("engine") or "openai"
    translate = make_translate_fn(
        engine, api_key, target_language, job.get("detected_language"), progress_callback(job, "translating")
    )
    segments = job.get("segments")
    if not segments:
        msg = "This job has no structured transcript to translate"
        raise ValueError(msg)
    translated = await asyncio.to_thread(speakers.translate_segments, versions.base_segments(segments), translate)
    return versions.add_translation(
        job, target_language, [s["translation"] for s in translated], engine=engine, source=job.get("detected_language")
    )


def _parse_transcript_segments(transcript: str) -> list[dict[str, Any]]:
    """Parse transcript text into segments with timestamps.

    Args:
        transcript: Formatted transcript text with timestamps

    Returns:
        List of segment dictionaries with start, end, text, and optional speaker
    """
    segments = []
    lines = transcript.split("\n")

    for line in lines:
        line = line.strip()
        if not line:
            continue

        # Try to match format with speaker: [Speaker] [HH:MM:SS - HH:MM:SS] text
        speaker_match = re.match(r"^\[([^\]]+)\]\s*\[(\d{2}):(\d{2}):(\d{2})\s*-\s*(\d{2}):(\d{2}):(\d{2})\]\s*(.+)$", line)
        if speaker_match:
            speaker, start_h, start_m, start_s, end_h, end_m, end_s, text = speaker_match.groups()
            segments.append(
                {
                    "speaker": speaker,
                    "start": int(start_h) * 3600 + int(start_m) * 60 + int(start_s),
                    "end": int(end_h) * 3600 + int(end_m) * 60 + int(end_s),
                    "text": text.strip(),
                }
            )
            continue

        # Try to match format without speaker: [HH:MM:SS - HH:MM:SS] text
        no_speaker_match = re.match(r"^\[(\d{2}):(\d{2}):(\d{2})\s*-\s*(\d{2}):(\d{2}):(\d{2})\]\s*(.+)$", line)
        if no_speaker_match:
            start_h, start_m, start_s, end_h, end_m, end_s, text = no_speaker_match.groups()
            segments.append(
                {
                    "start": int(start_h) * 3600 + int(start_m) * 60 + int(start_s),
                    "end": int(end_h) * 3600 + int(end_m) * 60 + int(end_s),
                    "text": text.strip(),
                }
            )

    return segments


def _format_as_txt(segments: list[dict[str, Any]]) -> str:
    """Format segments as plain text."""
    lines = []
    for seg in segments:
        speaker_prefix = f"[{seg['speaker']}] " if seg.get("speaker") else ""
        lines.append(f"{speaker_prefix}{seg['text']}")
    return "\n".join(lines)


def _format_as_vtt(segments: list[dict[str, Any]]) -> str:
    """Format segments as WebVTT."""
    lines = ["WEBVTT", ""]

    for i, seg in enumerate(segments, 1):
        start_time = _format_vtt_time(seg["start"])
        end_time = _format_vtt_time(seg["end"])
        lines.append(str(i))
        lines.append(f"{start_time} --> {end_time}")
        if seg.get("speaker"):
            lines.append(f"<v {seg['speaker']}>{seg['text']}")
        else:
            lines.append(seg["text"])
        lines.append("")

    return "\n".join(lines)


def _format_as_srt(segments: list[dict[str, Any]]) -> str:
    """Format segments as SRT."""
    lines = []

    for i, seg in enumerate(segments, 1):
        start_time = _format_srt_time(seg["start"])
        end_time = _format_srt_time(seg["end"])
        lines.append(str(i))
        lines.append(f"{start_time} --> {end_time}")
        speaker_prefix = f"[{seg['speaker']}] " if seg.get("speaker") else ""
        lines.append(f"{speaker_prefix}{seg['text']}")
        lines.append("")

    return "\n".join(lines)


def _format_vtt_time(seconds: int) -> str:
    """Format seconds as VTT timestamp (HH:MM:SS.mmm)."""
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.000"


def _format_srt_time(seconds: int) -> str:
    """Format seconds as SRT timestamp (HH:MM:SS,mmm)."""
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:02d},000"


_MEDIA_TYPES = {
    "txt": "text/plain",
    "vtt": "text/vtt",
    "srt": "application/x-subrip",
    "json": "application/json",
}


def _render_download(job: dict[str, Any], fmt: str, language: str | None, diarization: str | None, both: bool) -> str:  # noqa: FBT001
    """The export for one (language, diarization) pair; unstructured results are parsed on the fly."""
    if versions.has_versions(job):
        try:
            return versions.render(job, fmt, language=language, dia_id=diarization, both=both)
        except versions.VersionError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
    segments = _parse_transcript_segments(job["result"])  # the engine returned text without timestamps
    if not segments:
        raise HTTPException(status_code=404, detail="No segments found in transcript")
    if fmt == "json":
        return json.dumps({"segments": segments}, ensure_ascii=False, indent=2)
    return {"txt": _format_as_txt, "vtt": _format_as_vtt, "srt": _format_as_srt}[fmt](segments)


@download_router.get("/jobs/{job_id}/download")
async def download_transcript(
    job: dict[str, Any] = Depends(owned_job_for_download),
    format: str = Query("txt", pattern="^(txt|vtt|srt|json)$"),  # noqa: A002
    language: str | None = Query(None, description="'original' (default) or the language of a stored translation"),
    diarization: str | None = Query(None, description="Diarization version id (default: the active one)"),
    bilingual: bool = Query(False, description="Original and translation together (needs language)"),  # noqa: FBT001, FBT003
    translated: bool = Query(False, description="Legacy: the most recent translation"),  # noqa: FBT001, FBT003
) -> PlainTextResponse:
    """Download one chosen (language, diarization) combination, with speaker names applied as ``Name: text``.

    Every version stays available: pick the language (``original`` or any stored translation) and the diarization
    version explicitly; ``bilingual=true`` puts original and translation in one file.
    """
    if job["status"] != "completed":
        raise HTTPException(status_code=400, detail=f"Job not completed. Status: {job['status']}")

    if not job.get("downloaded_at"):  # starts the grace period of retention=delete
        job["downloaded_at"] = _now_iso()
        retention.apply_expiry(job)
        await store.save(job)

    if not job.get("result"):
        raise HTTPException(status_code=404, detail="No transcript available")

    language = language or (versions.latest_language(job) if translated else None)
    content = _render_download(job, format, language, diarization, bilingual)

    return PlainTextResponse(
        content=content,
        media_type=_MEDIA_TYPES[format],
        headers={"Content-Disposition": f'attachment; filename="transcript.{format}"'},
    )
