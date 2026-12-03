"""restore-prod-backup.sh: restore a production backup into a SCRATCH stack and check it (bead vtt-o7j).

docker is a stub that records its arguments and plays aws (downloads write small fake backup files into the mounted
directory), pg_restore and psql, so the tests need neither Docker nor AWS.
"""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests import AWS_TEST_DIR, PROD_COMPOSE, write_executable

SCRIPT = AWS_TEST_DIR / "restore-prod-backup.sh"
SCRATCH_COMPOSE = AWS_TEST_DIR / "compose.restore.yml"
ACCOUNT = "111111111111"
STUB_DOCKER = f"""#!/bin/sh
echo "$*" >> "$LOG"
sdir=""
for a; do case $a in *:/s) sdir=${{a%:/s}} ;; esac; done
tables() {{ printf '%s' "${{1:-api_keys|0\\ntranscription_jobs|2\\nusers|3\\n}}"; }}
case "$*" in
  *"sts get-caller-identity"*) echo {ACCOUNT} ;;
  *"s3 ls"*)
    echo "2026-12-01 03:31:00 5 prod/20261201T030000Z/SHA256SUMS"
    echo "2026-12-02 03:31:00 5 prod/20261202T030000Z/SHA256SUMS"
    echo "2026-12-02 03:30:00 5 prod/20261202T030000Z/db.dump"
    echo "2026-12-03 03:30:00 5 prod/20261203T030000Z/db.dump" ;;
  *"s3 cp"*)
    for last; do :; done
    case ${{last##*/}} in
      db.dump) echo PGDMP > "$sdir/db.dump"; [ -z "${{STUB_CORRUPT:-}}" ] || echo tampered >> "$sdir/db.dump" ;;
      tables.txt) tables "${{STUB_TABLES:-}}" | sed 's/\\\\n/\\n/g' > "$sdir/tables.txt" ;;
      files.tar.gz) echo old-archive > "$sdir/files.tar.gz" ;;  # only in backups taken before vtt-storage-capacity
      SHA256SUMS)
        (cd "$sdir"
         echo PGDMP > db.dump; tables "${{STUB_TABLES:-}}" | sed 's/\\\\n/\\n/g' > tables.txt
         if [ -n "${{STUB_OLD_FORMAT:-}}" ]; then echo old-archive > files.tar.gz; sha256sum db.dump files.tar.gz tables.txt
         else sha256sum db.dump tables.txt; fi > SHA256SUMS
         rm -f db.dump tables.txt files.tar.gz) ;;
    esac ;;
  *pg_restore*) [ -z "${{STUB_RESTORE_FAIL:-}}" ] || exit 1 ;;
  *psql*) tables "${{STUB_RESTORED:-${{STUB_TABLES:-}}}}" | sed 's/\\\\n/\\n/g' ;;
esac
exit 0
"""


class Box:
    """A throwaway stack directory with the script, the scratch compose file and a stub docker."""

    def __init__(self, root: Path) -> None:
        self.dir = root / "stack"
        self.dir.mkdir()
        write_executable(self.dir / "restore-prod-backup.sh", SCRIPT.read_text())
        (self.dir / "compose.restore.yml").write_text(SCRATCH_COMPOSE.read_text())
        (self.dir / "table-counts.sql").write_text((AWS_TEST_DIR / "table-counts.sql").read_text())
        self.bin = root / "bin"
        self.bin.mkdir()
        write_executable(self.bin / "docker", STUB_DOCKER)
        self.log = root / "docker.log"
        self.log.write_text("")

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        full_env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "LOG": str(self.log), **env}
        return subprocess.run(
            [str(self.dir / "restore-prod-backup.sh"), *args], capture_output=True, text=True, env=full_env, check=False
        )

    @property
    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    def downloads(self) -> list[str]:
        return [m.group(0) for c in self.calls if "s3 cp" in c if (m := re.search(r"s3://\S+", c))]


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_the_latest_complete_backup_is_restored_checked_and_the_scratch_stack_removed(box: Box) -> None:
    result = box.run()

    assert result.returncode == 0, result.stderr
    assert "RESTORE OK prod/20261202T030000Z" in result.stdout  # 20261203 has no SHA256SUMS: unfinished, so ignored
    prefixes = {u.rsplit("/", 1)[0] for u in box.downloads()}
    assert prefixes == {f"s3://vtt-backups-{ACCOUNT}/prod/20261202T030000Z"}
    restore = next(c for c in box.calls if "pg_restore" in c)
    assert "exec -T db pg_restore -U vtt -d vtt --no-owner --exit-on-error" in restore
    assert box.calls[-1].endswith("down -v --remove-orphans")
    assert not (box.dir / "restore-work").exists()


def test_a_named_backup_is_restored_instead_of_the_latest(box: Box) -> None:
    result = box.run("20261201T030000Z")

    assert result.returncode == 0, result.stderr
    assert {u.rsplit("/", 1)[0] for u in box.downloads()} == {f"s3://vtt-backups-{ACCOUNT}/prod/20261201T030000Z"}


@pytest.mark.parametrize(
    "name", ["../x", "prod", "20261201", "20261201T030000Z; reboot", "20261203T030000Z", "20200101T000000Z"]
)
def test_a_bad_or_unfinished_backup_name_is_refused_before_anything_starts(box: Box, name: str) -> None:
    result = box.run(name)

    assert result.returncode != 0
    assert not any("pg_restore" in c or " up " in c for c in box.calls)


def test_production_is_never_touched(box: Box) -> None:
    box.run()

    everything = "\n".join(box.calls)
    assert "vtt-prod" not in everything
    assert "compose.prod.yml" not in everything
    composes = [c for c in box.calls if c.startswith("compose ")]
    assert composes
    assert all(c.startswith("compose -p vtt-restore -f compose.restore.yml ") for c in composes)


def test_the_scratch_stack_is_its_own_pinned_project_with_no_published_port_and_no_prod_volume() -> None:
    scratch = yaml.safe_load(SCRATCH_COMPOSE.read_text())
    prod = yaml.safe_load(PROD_COMPOSE.read_text())

    assert scratch["name"] == "vtt-restore"
    assert set(scratch["services"]) == {"db"}
    db = scratch["services"]["db"]
    assert db["image"] == prod["services"]["db"]["image"]  # same PostgreSQL version as production: pg_restore needs it
    assert re.search(r":\d+\.\d+", db["image"])
    assert "ports" not in db
    assert "networks" not in scratch
    assert "external" not in str(scratch)
    assert db["mem_limit"]


def test_the_downloads_run_as_the_calling_user_with_a_pinned_image(box: Box) -> None:
    box.run()

    aws = [c for c in box.calls if c.startswith("run ") and "aws-cli" in c]
    assert aws
    for call in aws:
        assert f"--user {os.getuid()}:{os.getgid()}" in call
        assert re.search(r"amazon/aws-cli:\d+\.\d+\.\d+ ", call)


def test_a_corrupt_download_fails_the_checksum_and_restores_nothing(box: Box) -> None:
    result = box.run(STUB_CORRUPT="1")

    assert result.returncode != 0
    assert "RESTORE FAILED" in result.stderr
    assert not any("pg_restore" in c for c in box.calls)
    assert box.calls[-1].endswith("down -v --remove-orphans")


def test_a_restore_with_different_row_counts_fails(box: Box) -> None:
    result = box.run(STUB_RESTORED="api_keys|0\\ntranscription_jobs|2\\nusers|2\\n")

    assert result.returncode != 0
    assert "RESTORE FAILED" in result.stderr
    assert "users" in result.stderr


def test_a_restore_missing_a_table_fails(box: Box) -> None:
    result = box.run(STUB_RESTORED="api_keys|0\\nusers|3\\n")

    assert result.returncode != 0
    assert "transcription_jobs" in result.stderr


def test_a_backup_without_the_core_tables_fails_even_if_the_restore_matches_it(box: Box) -> None:
    result = box.run(STUB_TABLES="api_keys|0\\n")

    assert result.returncode != 0
    assert "users" in result.stderr


def test_a_failing_pg_restore_fails_and_still_removes_the_scratch_stack(box: Box) -> None:
    result = box.run(STUB_RESTORE_FAIL="1")

    assert result.returncode != 0
    assert box.calls[-1].endswith("down -v --remove-orphans")


def test_keep_leaves_the_scratch_stack_up_for_inspection(box: Box) -> None:
    result = box.run(KEEP="1")

    assert result.returncode == 0, result.stderr
    assert not box.calls[-1].endswith(
        "down -v --remove-orphans"
    )  # the opening down clears an earlier drill; the last must not
    assert (box.dir / "restore-work").exists()


def test_a_backup_is_the_database_only_and_the_files_it_lists_are_what_is_fetched(box: Box) -> None:
    """Since vtt-storage-capacity production keeps no user files on the box: a backup is the dump and its row counts."""
    result = box.run()

    assert result.returncode == 0, result.stderr
    fetched = [u.rsplit("/", 1)[1] for u in box.downloads()]
    assert fetched[0] == "SHA256SUMS"  # read first: it says what the backup holds
    assert sorted(fetched[1:]) == ["db.dump", "tables.txt"]


def test_a_backup_from_before_the_move_still_restores_and_its_archive_is_verified(box: Box) -> None:
    result = box.run(STUB_OLD_FORMAT="1")

    assert result.returncode == 0, result.stderr
    assert "files.tar.gz" in [u.rsplit("/", 1)[1] for u in box.downloads()]
