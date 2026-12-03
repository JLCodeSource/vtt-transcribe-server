"""Where a job's media lives: its uploaded audio (the only file a job keeps; texts and versions are in the database)."""

import functools
import os
import shutil
import tempfile
from collections.abc import Iterable, Iterator
from itertools import islice
from pathlib import Path
from typing import Any

import boto3
from botocore.exceptions import ClientError


def file_name(job: dict[str, Any]) -> str:
    """The audio's file name inside the job's folder (``input.<ext>``); the folder itself depends on the store."""
    return Path(job["audio_path"]).name


def remove_stale_folders(root: Path, cutoff: float, *, spare: set[str]) -> list[str]:
    """Delete the sub-folders of ``root`` last changed before ``cutoff`` (epoch seconds) whose names are not in
    ``spare``; files beside them are left alone. Returns the removed names, sorted."""
    if not root.is_dir():
        return []
    removed = []
    for entry in sorted(root.iterdir()):
        if entry.is_dir() and entry.name not in spare and entry.stat().st_mtime < cutoff:
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(entry.name)
    return removed


class LocalMediaStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def job_dir(self, job_id: str) -> Path:
        return self.root / job_id

    def commit(self, job: dict[str, Any]) -> None:
        pass

    def local_path(self, job: dict[str, Any]) -> Path:
        return Path(job["audio_path"])

    def delete_job(self, job: dict[str, Any]) -> None:
        shutil.rmtree(self.job_dir(job["job_id"]), ignore_errors=True)

    def sizes_of(self, jobs: Iterable[dict[str, Any]]) -> dict[str, int]:
        """Bytes in each given job's folder, by job id."""
        return {
            job["job_id"]: sum(f.stat().st_size for f in self.job_dir(job["job_id"]).rglob("*") if f.is_file()) for job in jobs
        }

    def bytes_of(self, jobs: Iterable[dict[str, Any]]) -> int:
        """Bytes in the given jobs' folders."""
        return sum(self.sizes_of(jobs).values())

    def release(self, job: dict[str, Any]) -> None:
        """Nothing to do: the job folder is the store, not a cache."""

    def delete_user(self, user_id: int) -> None:
        """Nothing to do: local folders are per job, and the caller deletes each of the user's jobs."""

    def sweep_orphans(self, cutoff: float, known: set[str]) -> list[str]:
        """Delete job folders not in ``known`` last changed before ``cutoff`` (epoch seconds); other files are left."""
        return remove_stale_folders(self.root, cutoff, spare=known)

    def trim_cache(self, cutoff: float, keep: set[str]) -> list[str]:  # type: ignore[empty-body]
        """Nothing to do: there is no cache, the job folders are the store."""


def owner_prefix(user_id: Any) -> str:
    """Everything a user has in the bucket: ``users/<id>/`` (deleting an account deletes this prefix)."""
    return f"users/{user_id}/"


def job_prefix(user_id: Any, job_id: str) -> str:
    return f"{owner_prefix(user_id)}jobs/{job_id}/"


def job_id_of(key: str) -> str | None:
    """The job a key belongs to (``users/<id>/jobs/<job>/<file>``), or ``None`` for anything else."""
    parts = key.split("/")
    return parts[3] if len(parts) >= 5 and parts[0] == "users" and parts[2] == "jobs" else None


class S3MediaStore:
    def __init__(self, bucket: str, cache: Path, *, region: str | None = None, endpoint_url: str | None = None) -> None:
        self.bucket = bucket
        self.cache = cache
        self.client = boto3.client("s3", region_name=region, endpoint_url=endpoint_url)

    def job_dir(self, job_id: str) -> Path:
        return self.cache / job_id

    def _drop_cache(self, job_id: str) -> None:
        shutil.rmtree(self.job_dir(job_id), ignore_errors=True)

    def key(self, job: dict[str, Any]) -> str:
        return job_prefix(job["user_id"], job["job_id"]) + file_name(job)

    def commit(self, job: dict[str, Any]) -> None:
        self.client.upload_file(job["audio_path"], self.bucket, self.key(job))

    def local_path(self, job: dict[str, Any]) -> Path:
        path = self.job_dir(job["job_id"]) / file_name(job)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                self.client.download_file(self.bucket, self.key(job), str(path))
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey"}:
                    raise FileNotFoundError(self.key(job)) from exc
                raise
        return path

    def _objects(self, prefix: str) -> Iterator[dict[str, Any]]:
        for page in self.client.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=prefix):
            yield from page.get("Contents", [])

    def _keys(self, prefix: str) -> Iterator[str]:
        return (obj["Key"] for obj in self._objects(prefix))

    def _delete_keys(self, keys: Iterable[str]) -> None:
        pending = iter(keys)
        while batch := list(islice(pending, 1000)):  # delete_objects takes at most 1000 keys
            self.client.delete_objects(Bucket=self.bucket, Delete={"Objects": [{"Key": k} for k in batch]})

    def delete_job(self, job: dict[str, Any]) -> None:
        job_id, user_id = job["job_id"], job.get("user_id")
        if user_id is not None:
            self._delete_keys(self._keys(job_prefix(user_id, job_id)))
        else:  # owner unknown: find the job by id (a scan, but only for jobs missing from memory)
            self._delete_keys(k for k in self._keys("users/") if job_id_of(k) == job_id)
        self._drop_cache(job_id)

    def delete_user(self, user_id: int) -> None:
        self._delete_keys(self._keys(owner_prefix(user_id)))

    def sizes_of(self, jobs: Iterable[dict[str, Any]]) -> dict[str, int]:
        """Bytes in the bucket for each given job, by job id: one listing per owner, not one per job."""
        wanted: dict[Any, set[str]] = {}
        for job in jobs:
            wanted.setdefault(job.get("user_id"), set()).add(job["job_id"])
        sizes = {job_id: 0 for ids in wanted.values() for job_id in ids}
        for owner, ids in wanted.items():
            for obj in self._objects(f"{owner_prefix(owner)}jobs/"):
                job_id = job_id_of(obj["Key"])
                if job_id in ids:
                    sizes[job_id] += obj["Size"]
        return sizes

    def bytes_of(self, jobs: Iterable[dict[str, Any]]) -> int:
        """Bytes in the bucket for the given jobs."""
        return sum(self.sizes_of(jobs).values())

    def release(self, job: dict[str, Any]) -> None:
        """Drop the job's cached copy (the bucket keeps the original)."""
        self._drop_cache(job["job_id"])

    def sweep_orphans(self, cutoff: float, known: set[str]) -> list[str]:
        """Delete objects of jobs not in ``known`` whose newest object is older than ``cutoff`` (epoch seconds)."""
        newest: dict[str, float] = {}
        keys: dict[str, list[str]] = {}
        for obj in self._objects("users/"):
            job_id = job_id_of(obj["Key"])
            if job_id is None or job_id in known:
                continue
            newest[job_id] = max(newest.get(job_id, 0.0), obj["LastModified"].timestamp())
            keys.setdefault(job_id, []).append(obj["Key"])
        removed = sorted(job_id for job_id, stamp in newest.items() if stamp < cutoff)
        self._delete_keys(key for job_id in removed for key in keys[job_id])
        for job_id in removed:
            self._drop_cache(job_id)
        return removed

    def trim_cache(self, cutoff: float, keep: set[str]) -> list[str]:
        """Remove cached job folders older than ``cutoff``, except ``keep`` (jobs queued or running)."""
        return remove_stale_folders(self.cache, cutoff, spare=keep)


class MediaConfigError(RuntimeError):
    """``VTT_MEDIA_STORE`` / ``VTT_MEDIA_BUCKET`` do not describe a usable store."""


def data_root() -> Path:
    """The folder holding one sub-folder per job (``VTT_DATA_DIR``): the store itself when local, the cache for S3."""
    return Path(os.environ.get("VTT_DATA_DIR") or Path(tempfile.gettempdir()) / "vtt-jobs")


@functools.cache
def _s3_store(bucket: str, cache: Path, region: str | None, endpoint_url: str | None) -> S3MediaStore:
    return S3MediaStore(bucket, cache, region=region, endpoint_url=endpoint_url)


def current() -> LocalMediaStore | S3MediaStore:
    """The store the settings ask for: ``VTT_MEDIA_STORE`` ``local`` (default) or ``s3`` with ``VTT_MEDIA_BUCKET``.

    S3 credentials are never configured here: boto3 finds them itself (in production, the box's instance role).
    ``VTT_MEDIA_ENDPOINT_URL`` points at another S3-compatible service (a local MinIO for development).
    """
    kind = (os.environ.get("VTT_MEDIA_STORE") or "local").strip().lower()
    if kind == "local":
        return LocalMediaStore(data_root())
    if kind != "s3":
        msg = f"VTT_MEDIA_STORE must be local or s3, not {kind!r}"
        raise MediaConfigError(msg)
    bucket = (os.environ.get("VTT_MEDIA_BUCKET") or "").strip()
    if not bucket:
        msg = "VTT_MEDIA_STORE=s3 needs VTT_MEDIA_BUCKET"
        raise MediaConfigError(msg)
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or None
    return _s3_store(bucket, data_root(), region, os.environ.get("VTT_MEDIA_ENDPOINT_URL") or None)


def reset() -> None:
    """Forget the S3 client (tests start a fresh fake S3 each time)."""
    _s3_store.cache_clear()
