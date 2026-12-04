"""deploy/aws-test/migrate-prod-storage.sh: production's job audio to S3, its database onto the data volume, safely.

Run in a temp stack folder against a stub `docker` (it answers the AWS CLI, psql and volume commands from canned text and
records every call), a stub `mountpoint` and a stub update-prod.sh, so nothing real is touched. The account id below is
a placeholder.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, write_executable

SCRIPT = AWS_TEST_DIR / "migrate-prod-storage.sh"
BUCKET = "vtt-media-000000000000"
STUB_DOCKER = r"""#!/bin/sh
echo "$*" >> "$LOG"
case "$*" in
  *"sts get-caller-identity"*) echo 000000000000 ;;
  # The box role may list the media bucket only under users/, as tofu/media.tf grants: head-bucket and unprefixed
  # listings are refused with 403, as AWS does.
  *"s3api head-bucket"*) echo "An error occurred (403) when calling the HeadBucket operation: Forbidden" >&2; exit 254 ;;
  *"s3api list-objects-v2"*"--prefix users/"*) [ -z "${STUB_NO_BUCKET:-}" ] || exit 254 ;;
  *"s3api list-objects-v2"*) exit 254 ;;
  *"transcription_jobs"*) printf 'j1 7\nj2 8\n' ;;
  *"psql"*"-F|"*) cat "$STUB_DIR/counts.$(cat "$STUB_DIR/phase" 2>/dev/null || echo before)" ;;
  *"ls -A /mnt/pgdata"*) cat "$STUB_DIR/pgdata.ls" 2>/dev/null ;;
  *"find /jobs"*) printf 'j1/input.mp3 5\nj2/input.wav 7\norphan/input.mp3 3\n' ;;
  *"s3 ls"*) cat "$STUB_DIR/bucket.ls" ;;
  *"compose"*" up "*) echo after > "$STUB_DIR/phase" ;;
esac
exit 0
"""
LISTING = (
    "2026-12-03 01:00:00          5 users/7/jobs/j1/input.mp3\n2026-12-03 01:00:00          7 users/8/jobs/j2/input.wav\n"
)
COUNTS = "users|3\ntranscription_jobs|2\napi_keys|0\n"


class Stack:
    def __init__(self, root: Path) -> None:
        self.dir = root / "stack"
        self.dir.mkdir()
        self.pgmount = root / "srv" / "vtt-pgdata"
        (self.pgmount / "pgdata").mkdir(parents=True)
        self.stub = root / "stub"
        self.stub.mkdir()
        bindir = root / "bin"
        bindir.mkdir()
        write_executable(self.dir / "migrate-prod-storage.sh", SCRIPT.read_text())
        write_executable(self.dir / "update-prod.sh", '#!/bin/sh\necho "update-prod.sh" >> "$LOG"\ndocker compose up -d\n')
        (self.dir / "table-counts.sql").write_text("select 1;\n")
        (self.dir / ".env").write_text("PROD_POSTGRES_PASSWORD=x\n")
        (self.dir / ".release.env").write_text("VTT_SERVER_TAG=0.4.0-local\n")
        write_executable(bindir / "docker", STUB_DOCKER)
        write_executable(bindir / "mountpoint", '#!/bin/sh\n[ -z "$STUB_UNMOUNTED" ]\n')
        (self.stub / "bucket.ls").write_text(LISTING)
        (self.stub / "counts.before").write_text(COUNTS)
        (self.stub / "counts.after").write_text(COUNTS)
        self.bin = bindir
        self.log = root / "calls.log"

    @property
    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def calls_with(self, *fragments: str) -> list[str]:
        """The recorded calls that contain any of the fragments."""
        return [call for call in self.calls if any(fragment in call for fragment in fragments)]

    @property
    def env(self) -> str:
        return (self.dir / ".env").read_text()

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        full = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "LOG": str(self.log),
            "STUB_DIR": str(self.stub),
            "STUB_UNMOUNTED": "",
            "MIGRATE_PGMOUNT": str(self.pgmount),
            **env,
        }
        return subprocess.run(
            [str(self.dir / "migrate-prod-storage.sh"), *args], capture_output=True, text=True, env=full, check=False
        )


@pytest.fixture
def stack(tmp_path: Path) -> Stack:
    return Stack(tmp_path)


def test_it_refuses_to_start_before_the_data_volume_is_mounted(stack: Stack) -> None:
    result = stack.run(STUB_UNMOUNTED="1")

    assert result.returncode == 1
    assert "not mounted" in result.stderr
    assert not stack.calls_with("stop")  # production was not touched


def test_every_job_folder_goes_to_its_owners_prefix_and_orphans_are_left_and_reported(stack: Stack) -> None:
    result = stack.run()

    assert result.returncode == 0, result.stderr
    syncs = stack.calls_with(" s3 sync ")
    assert any(f"/jobs/j1/ s3://{BUCKET}/users/7/jobs/j1/ --size-only" in call for call in syncs)
    assert any(f"/jobs/j2/ s3://{BUCKET}/users/8/jobs/j2/ --size-only" in call for call in syncs)
    assert not any("orphan" in call for call in syncs)
    assert "orphan" in result.stdout  # said, not uploaded: the server's sweep deletes it later


def test_the_server_stops_before_anything_is_copied_and_production_comes_back_on_the_new_layout(stack: Stack) -> None:
    stack.run()
    calls = stack.calls

    stop = next(i for i, call in enumerate(calls) if "stop server" in call)
    first_sync = next(i for i, call in enumerate(calls) if " s3 sync " in call)
    assert stop < first_sync
    assert calls.index("update-prod.sh") > first_sync


def test_the_database_is_copied_onto_the_volume_once_and_then_marked(stack: Stack) -> None:
    stack.run()
    copies = stack.calls_with("vtt-prod_pgdata:/from:ro")

    assert len(copies) == 1
    assert "stop db" in "\n".join(stack.calls)
    assert stack.calls_with(".vtt-pgdata-migrated")


def test_a_database_already_on_the_volume_is_not_copied_again(stack: Stack) -> None:
    (stack.pgmount / ".vtt-pgdata-migrated").write_text("")

    result = stack.run()

    assert result.returncode == 0, result.stderr
    assert not stack.calls_with("vtt-prod_pgdata:/from:ro")


def test_an_unexpected_database_folder_on_the_volume_is_refused_not_overwritten(stack: Stack) -> None:
    (stack.stub / "pgdata.ls").write_text("PG_VERSION\n")  # data there, but this script did not put it there

    result = stack.run()

    assert result.returncode == 1
    assert "not empty" in result.stderr
    assert not stack.calls_with("vtt-prod_pgdata:/from:ro")
    assert "PROD_MEDIA_BUCKET" not in stack.env


def test_the_bucket_is_written_to_env_last_and_only_once(stack: Stack) -> None:
    for _ in range(2):
        assert stack.run().returncode == 0

    assert stack.env.count("PROD_MEDIA_BUCKET=") == 1
    assert f"PROD_MEDIA_BUCKET={BUCKET}" in stack.env


def test_a_file_missing_from_the_bucket_stops_the_migration_before_production_moves(stack: Stack) -> None:
    (stack.stub / "bucket.ls").write_text(LISTING.splitlines()[0] + "\n")  # j2 did not arrive

    result = stack.run()

    assert result.returncode == 1
    assert "j2/input.wav" in result.stderr
    assert "PROD_MEDIA_BUCKET" not in stack.env
    assert "update-prod.sh" not in stack.calls


def test_row_counts_that_differ_after_the_move_fail_loudly(stack: Stack) -> None:
    (stack.stub / "counts.after").write_text("users|2\ntranscription_jobs|2\napi_keys|0\n")

    result = stack.run()

    assert result.returncode == 1
    assert "row counts differ" in result.stderr


def test_cleanup_removes_the_old_volumes_only_after_a_finished_migration(stack: Stack) -> None:
    refused = stack.run("--cleanup")
    assert refused.returncode == 1
    assert not stack.calls_with("volume rm")

    (stack.pgmount / ".vtt-pgdata-migrated").write_text("")
    (stack.dir / ".env").write_text(f"PROD_MEDIA_BUCKET={BUCKET}\n")
    result = stack.run("--cleanup")

    assert result.returncode == 0, result.stderr
    assert "volume rm vtt-prod_pgdata vtt-prod_data vtt-prod_uploads" in stack.calls


def test_deploy_ships_the_migration_script_and_makes_it_executable() -> None:
    deploy = (AWS_TEST_DIR / "deploy.sh").read_text()
    stack_files = re.search(r'STACK_FILES="([^"]*)"', deploy)

    assert stack_files
    assert "migrate-prod-storage.sh" in stack_files.group(1).split()
    assert re.search(r"chmod \+x .*migrate-prod-storage\.sh", deploy)


def test_it_holds_the_update_lock_so_the_timer_cannot_apply_production_meanwhile(stack: Stack) -> None:
    """update.sh runs update-prod.sh every 5 minutes under .update.lock: the migration must hold the same lock."""
    write_executable(stack.bin / "flock", '#!/bin/sh\necho "flock $*" >> "$LOG"\n')

    result = stack.run()

    assert result.returncode == 0, result.stderr
    assert (stack.dir / ".update.lock").exists()
    assert stack.calls[0] == "flock -w 600 9"  # before anything else happens


def test_the_bucket_check_stays_within_the_roles_users_prefix(stack: Stack) -> None:
    result = stack.run()
    assert result.returncode == 0, result.stderr
    assert not stack.calls_with("head-bucket")


def test_an_unreachable_bucket_stops_the_migration_before_anything_moves(stack: Stack) -> None:
    result = stack.run(STUB_NO_BUCKET="1")
    assert result.returncode != 0
    assert "is not reachable" in result.stderr
    assert not stack.calls_with(" stop", "s3 sync")
