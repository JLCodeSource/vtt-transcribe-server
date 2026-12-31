"""backup-prod.sh: nightly dump and files of production, uploaded with the instance role.

docker is replaced by a stub that records its arguments (aws, tar, pg_dump and psql all run through it), so the tests need
neither Docker nor AWS.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, write_executable

SCRIPT = AWS_TEST_DIR / "backup-prod.sh"
ACCOUNT = "111111111111"  # a made-up account id: the script reads the real one from STS at run time
STUB_DOCKER = f"""#!/bin/sh
echo "$*" >> "$LOG"
case "$*" in
  *" ps -q db"*) [ -n "${{STUB_NOT_RUNNING:-}}" ] || echo dbid ;;
  *pg_dump*) [ -z "${{STUB_DUMP_FAIL:-}}" ] || exit 1; echo PGDMP-fake ;;
  *psql*) printf 'transcription_jobs|2\\nusers|3\\n' ;;
  *"sts get-caller-identity"*) echo {ACCOUNT} ;;
  *"s3 cp"*) [ -z "${{STUB_UPLOAD_FAIL:-}}" ] || exit 1 ;;
  *" tar "*) for a; do case $a in *:/out) echo files > "${{a%:/out}}/files.tar.gz" ;; esac; done ;;
esac
exit 0
"""


class Box:
    """A throwaway stack directory with the script and a stub docker."""

    def __init__(self, root: Path) -> None:
        self.dir = root / "stack"
        self.dir.mkdir()
        write_executable(self.dir / "backup-prod.sh", SCRIPT.read_text())
        (self.dir / "box-lib.sh").write_text((AWS_TEST_DIR / "box-lib.sh").read_text())
        (self.dir / ".env").write_text("PROD_POSTGRES_PASSWORD=d\n")
        (self.dir / ".release.env").write_text("VTT_SERVER_TAG=0.3.0-local\n")
        (self.dir / "table-counts.sql").write_text((AWS_TEST_DIR / "table-counts.sql").read_text())
        self.bin = root / "bin"
        self.bin.mkdir()
        write_executable(self.bin / "docker", STUB_DOCKER)
        self.log = root / "docker.log"
        self.log.write_text("")

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        return self.run_with(**env)

    def run_with(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        full_env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "LOG": str(self.log), **env}
        return subprocess.run(
            [str(self.dir / "backup-prod.sh"), *args], capture_output=True, text=True, env=full_env, check=False
        )

    @property
    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    @property
    def state(self) -> Path:
        return self.dir / "backup-state"

    def uploads(self) -> list[str]:
        """The s3 destinations of every upload, in order."""
        return [m.group(0) for c in self.calls if "s3 cp" in c if (m := re.search(r"s3://\S+", c))]


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_a_backup_dumps_the_database_in_custom_format_and_uploads_everything_to_one_prefix(box: Box) -> None:
    result = box.run()

    assert result.returncode == 0, result.stderr
    dump = next(c for c in box.calls if "pg_dump" in c)
    assert "-f compose.prod.yml" in dump
    assert "exec -T db pg_dump -U vtt -Fc vtt" in dump
    uploads = box.uploads()
    prefixes = {u.rsplit("/", 1)[0] for u in uploads}
    assert len(prefixes) == 1
    assert re.fullmatch(rf"s3://vtt-backups-{ACCOUNT}/prod/\d{{8}}T\d{{6}}Z", prefixes.pop())
    assert [u.rsplit("/", 1)[1] for u in uploads] == ["db.dump", "tables.txt", "SHA256SUMS"]


def test_no_volume_is_archived_because_production_keeps_no_user_files_on_the_box(box: Box) -> None:
    """Job audio lives in the versioned media bucket and is deleted with its job: copying it into 30-day backups would
    keep a deleted user's audio a month longer. The box's volumes hold only the model download and a cache."""
    box.run()

    assert not any(" tar " in c for c in box.calls)
    assert not any("vtt-prod_" in c for c in box.calls)


def test_every_container_runs_as_the_calling_user_and_the_aws_cli_image_is_pinned(box: Box) -> None:
    box.run()

    runs = [c for c in box.calls if c.startswith("run ")]
    assert runs
    for call in runs:
        assert f"--user {os.getuid()}:{os.getgid()}" in call
    aws = [c for c in runs if "aws-cli" in c]
    assert aws
    for call in aws:
        assert re.search(r"amazon/aws-cli:\d+\.\d+\.\d+ ", call)
        assert "--network host" in call  # the host's network: the role is read as the host, untouched by imds-guard.sh
    assert all(re.search(r"alpine:\d+\.\d+\.\d+ ", c) for c in runs if " tar " in c)


def test_a_successful_backup_leaves_a_last_success_timestamp_and_no_failure_marker(box: Box) -> None:
    box.state.mkdir()
    (box.state / "last-failure").write_text("old\n")

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ prod/\d{8}T\d{6}Z\n", (box.state / "last-success").read_text())
    assert not (box.state / "last-failure").exists()


def test_the_table_counts_are_taken_and_the_checksum_file_goes_up_last_so_it_marks_a_complete_backup(box: Box) -> None:
    box.run()

    psql = next(c for c in box.calls if "psql" in c)
    assert "exec -T db psql -U vtt -d vtt" in psql
    assert "SHA256SUMS" in box.uploads()[-1]  # uploaded last: its presence means the backup is complete


def test_when_production_is_not_running_the_backup_skips_cleanly(box: Box) -> None:
    result = box.run(STUB_NOT_RUNNING="1")

    assert result.returncode == 0, result.stderr
    assert "SKIP" in result.stdout
    assert box.uploads() == []
    assert not (box.state / "last-success").exists()


def test_before_production_has_ever_been_applied_the_backup_skips_cleanly(box: Box) -> None:
    (box.dir / ".release.env").unlink()

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert "SKIP" in result.stdout
    assert box.calls == []


@pytest.mark.parametrize("failure", ["STUB_DUMP_FAIL", "STUB_UPLOAD_FAIL"])
def test_a_failure_exits_non_zero_and_leaves_a_failure_marker_but_keeps_the_last_success(box: Box, failure: str) -> None:
    box.state.mkdir()
    (box.state / "last-success").write_text("2026-01-01T00:00:00Z prod/20260101T000000Z\n")

    result = box.run(**{failure: "1"})

    assert result.returncode != 0
    assert (box.state / "last-success").read_text().startswith("2026-01-01")
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ", (box.state / "last-failure").read_text())
    assert "ERROR" in result.stderr


def test_a_failed_dump_uploads_nothing(box: Box) -> None:
    box.run(STUB_DUMP_FAIL="1")

    assert box.uploads() == []


@pytest.mark.parametrize("failure", [None, "STUB_DUMP_FAIL", "STUB_UPLOAD_FAIL"])
def test_the_staging_copy_is_removed_whatever_happens(box: Box, failure: str | None) -> None:
    box.run(**({failure: "1"} if failure else {}))

    leftovers = list(box.state.glob("staging*")) if box.state.exists() else []
    assert leftovers == []


def test_a_standby_box_takes_no_nightly_backup(box: Box) -> None:
    """Its stale copy would be the newest backup in the bucket, and the one `latest` restores."""
    (box.dir / ".env").write_text("PROD_POSTGRES_PASSWORD=d\nVTT_STANDBY=on\n")

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert "SKIP backup" in result.stdout
    assert "standby" in result.stdout
    assert box.calls == []


def test_the_final_backup_of_a_box_being_retired_is_taken_on_standby(box: Box) -> None:
    (box.dir / ".env").write_text("PROD_POSTGRES_PASSWORD=d\nVTT_STANDBY=on\n")

    result = box.run_with("--final")

    assert result.returncode == 0, result.stderr
    assert box.uploads()[-1].endswith("/SHA256SUMS")


def test_a_final_backup_with_no_database_fails_instead_of_skipping(box: Box) -> None:
    """The next step of a move destroys nothing yet, but it trusts this backup: "skipped" must not read as "taken"."""
    result = box.run_with("--final", STUB_NOT_RUNNING="1")

    assert result.returncode != 0
    assert box.uploads() == []


def test_an_unknown_backup_argument_is_refused(box: Box) -> None:
    assert box.run_with("--finale").returncode != 0
    assert box.calls == []
