"""Where a job's media lives: its uploaded audio (the only file a job keeps; texts and versions are in the database)."""

from pathlib import Path
from typing import Any


class S3MediaStore:
    def __init__(self, bucket: str, cache: Path, *, region: str | None = None, endpoint_url: str | None = None) -> None:
        self.bucket = bucket
        self.cache = cache

    def job_dir(self, job_id: str) -> Path:
        return self.cache / job_id

    def commit(self, job: dict[str, Any]) -> None:
        pass

    def local_path(self, job: dict[str, Any]) -> Path:
        return Path(job["audio_path"])
