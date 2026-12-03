"""What each user has stored: the one accounting behind both the storage cap and the upload buffer.

Bytes come from the media store itself (local folders, or the bucket in S3 mode), never from what a job once claimed.
Measuring can list a bucket, so it runs in a worker thread: use :func:`of_user` and :func:`by_user` from async code.
"""

import asyncio
import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from vtt_server import media

ACTIVE = {"pending", "processing"}  # queued or running: the recording is still needed
OUTPUT_KEYS = ("result", "raw_transcript", "segments", "translations", "diarizations")  # the texts a finished job keeps


@dataclass(frozen=True)
class Usage:
    """One user's stored bytes: all their ``audio``, the part of it still ``in_flight`` (queued or processing) and
    their retained ``outputs``. The storage cap counts ``audio``; the upload buffer counts :attr:`buffered`."""

    audio: int = 0
    in_flight: int = 0
    outputs: int = 0

    @property
    def buffered(self) -> int:
        """What counts against the upload buffer: recordings still queued or processing, plus retained outputs."""
        return self.in_flight + self.outputs


def output_bytes(job: dict[str, Any]) -> int:
    """The stored size of the job's retained texts: what the database keeps for them (UTF-8 JSON)."""
    kept = {key: job[key] for key in OUTPUT_KEYS if key in job}
    return len(json.dumps(kept, ensure_ascii=False, default=list).encode()) if kept else 0


def _snapshot(job: dict[str, Any]) -> dict[str, Any]:
    """The few fields measuring needs, copied on the event loop so a worker thread never reads a job being edited."""
    return {
        "job_id": job["job_id"],
        "user_id": job.get("user_id"),
        "active": job.get("status") in ACTIVE,
        "outputs": output_bytes(job),
    }


def measure(jobs: list[dict[str, Any]]) -> dict[int | None, Usage]:
    """Usage per owner for snapshots from :func:`_snapshot`. Blocking: one store listing per owner in S3 mode."""
    sizes = media.current().sizes_of(jobs)
    totals: dict[int | None, list[int]] = defaultdict(lambda: [0, 0, 0])
    for job in jobs:
        size = sizes.get(job["job_id"], 0)
        total = totals[job["user_id"]]
        total[0] += size
        total[1] += size if job["active"] else 0
        total[2] += job["outputs"]
    return {owner: Usage(*total) for owner, total in totals.items()}


async def by_user(user_ids: Iterable[int | None] | None = None) -> dict[int | None, Usage]:
    """Usage for the given users (default: everyone with a job); users with no jobs are missing."""
    from vtt_server.routes.transcription import jobs

    wanted = None if user_ids is None else set(user_ids)
    snapshots = [_snapshot(j) for j in list(jobs.values()) if wanted is None or j.get("user_id") in wanted]
    return await asyncio.to_thread(measure, snapshots)


async def of_user(user_id: int | None) -> Usage:
    """One user's usage (all zero when they have no jobs)."""
    return (await by_user([user_id])).get(user_id, Usage())
