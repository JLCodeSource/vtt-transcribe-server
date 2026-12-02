"""Where a job's media lives: its uploaded audio (the only file a job keeps; texts and versions are in the database)."""

from pathlib import Path
from typing import Any

import boto3


def file_name(job: dict[str, Any]) -> str:
    """The audio's file name inside the job's folder (``input.<ext>``); the folder itself depends on the store."""
    return Path(job["audio_path"]).name


class LocalMediaStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def job_dir(self, job_id: str) -> Path:
        return self.root / job_id

    def commit(self, job: dict[str, Any]) -> None:
        pass

    def local_path(self, job: dict[str, Any]) -> Path:
        return Path(job["audio_path"])

    def delete_job(self, job_id: str, user_id: int | None) -> None:
        pass

    def delete_user(self, user_id: int, job_ids: list[str]) -> None:
        pass


class S3MediaStore:
    def __init__(self, bucket: str, cache: Path, *, region: str | None = None, endpoint_url: str | None = None) -> None:
        self.bucket = bucket
        self.cache = cache
        self.client = boto3.client("s3", region_name=region, endpoint_url=endpoint_url)

    def job_dir(self, job_id: str) -> Path:
        return self.cache / job_id

    def key(self, job: dict[str, Any]) -> str:
        return f"users/{job['user_id']}/jobs/{job['job_id']}/{file_name(job)}"

    def commit(self, job: dict[str, Any]) -> None:
        self.client.upload_file(job["audio_path"], self.bucket, self.key(job))

    def local_path(self, job: dict[str, Any]) -> Path:
        path = self.job_dir(job["job_id"]) / file_name(job)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            self.client.download_file(self.bucket, self.key(job), str(path))
        return path

    def delete_job(self, job_id: str, user_id: int | None) -> None:
        pass

    def delete_user(self, user_id: int, job_ids: list[str]) -> None:
        pass
