"""Where a job's media lives: its uploaded audio (the only file a job keeps; texts and versions are in the database)."""

from pathlib import Path
from typing import Any

import boto3


class S3MediaStore:
    def __init__(self, bucket: str, cache: Path, *, region: str | None = None, endpoint_url: str | None = None) -> None:
        self.bucket = bucket
        self.cache = cache
        self.client = boto3.client("s3", region_name=region, endpoint_url=endpoint_url)

    def job_dir(self, job_id: str) -> Path:
        return self.cache / job_id

    def key(self, job: dict[str, Any]) -> str:
        return f"users/{job['user_id']}/jobs/{job['job_id']}/{Path(job['audio_path']).name}"

    def commit(self, job: dict[str, Any]) -> None:
        self.client.upload_file(job["audio_path"], self.bucket, self.key(job))

    def local_path(self, job: dict[str, Any]) -> Path:
        path = self.job_dir(job["job_id"]) / Path(job["audio_path"]).name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            self.client.download_file(self.bucket, self.key(job), str(path))
        return path
