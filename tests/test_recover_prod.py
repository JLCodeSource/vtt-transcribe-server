"""recover-prod.sh: restore a named backup into the LIVE production stack, behind an explicit confirmation (bead
vtt-backup-prod-recovery).

docker is a stub that records its arguments and plays aws (downloads write small fake backup files into the mounted
directory), pg_restore, psql and the server's health check, so the tests need neither Docker nor AWS.
"""

import re
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, run_with_stub_bin, write_executable

SCRIPT = AWS_TEST_DIR / "recover-prod.sh"
DOMAIN = "vtt-transcribe.co.uk"
BACKUP = "20261202T030000Z"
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
      files.tar.gz) echo old-archive > "$sdir/files.tar.gz" ;;
      SHA256SUMS)
        (cd "$sdir"
         echo PGDMP > db.dump; tables "${{STUB_TABLES:-}}" | sed 's/\\\\n/\\n/g' > tables.txt
         if [ -n "${{STUB_OLD_FORMAT:-}}" ]; then echo old-archive > files.tar.gz; sha256sum db.dump files.tar.gz tables.txt
         else sha256sum db.dump tables.txt; fi > SHA256SUMS
         rm -f db.dump tables.txt files.tar.gz) ;;
    esac ;;
  *pg_restore*) [ -z "${{STUB_RESTORE_FAIL:-}}" ] || exit 1 ;;
  *psql*) tables "${{STUB_RESTORED:-${{STUB_TABLES:-}}}}" | sed 's/\\\\n/\\n/g' ;;
  *"exec -T server"*) [ -z "${{STUB_HEALTH_FAIL:-}}" ] || exit 1 ;;
esac
exit 0
"""


class Box:
    """A throwaway stack directory with the script, a release file and a stub docker."""

    def __init__(self, root: Path) -> None:
        self.dir = root / "stack"
        self.dir.mkdir()
        write_executable(self.dir / "recover-prod.sh", SCRIPT.read_text())
        (self.dir / ".env").write_text("PROD_POSTGRES_PASSWORD=x\n")
        (self.dir / ".release.env").write_text("VTT_SERVER_TAG=0.4.0\n")
        (self.dir / "table-counts.sql").write_text((AWS_TEST_DIR / "table-counts.sql").read_text())
        self.bin = root / "bin"
        self.bin.mkdir()
        write_executable(self.bin / "docker", STUB_DOCKER)
        self.log = root / "docker.log"
        self.log.write_text("")

    def run(self, *args: str, stdin: str = "", **env: str) -> subprocess.CompletedProcess[str]:
        return run_with_stub_bin(self.dir / "recover-prod.sh", args, self.bin, self.log, stdin, **env)

    @property
    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    def index(self, needle: str) -> int:
        """Where in the recorded docker calls the first one containing `needle` is (fails the test if none is)."""
        return next(i for i, c in enumerate(self.calls) if needle in c)

    def downloads(self) -> list[str]:
        return [m.group(0) for c in self.calls if "s3 cp" in c if (m := re.search(r"s3://\S+", c))]


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_without_a_backup_name_nothing_happens(box: Box) -> None:
    result = box.run("--yes")

    assert result.returncode != 0
    assert box.calls == []


@pytest.mark.parametrize("name", ["latest", "../x", "prod", "20261201", "20261201T030000Z; reboot", ""])
def test_only_a_full_backup_id_is_accepted_and_latest_is_not(box: Box, name: str) -> None:
    result = box.run(name, "--yes")

    assert result.returncode != 0
    assert box.calls == []


@pytest.mark.parametrize("typed", ["", "yes\n", "y\n", "vtt-transcribe\n", f"edge.{DOMAIN}\n", f"{DOMAIN}.evil\n"])
def test_without_yes_anything_but_the_production_domain_refuses(box: Box, typed: str) -> None:
    result = box.run(BACKUP, stdin=typed)

    assert result.returncode != 0
    assert "refus" in result.stderr.lower()
    assert box.calls == []  # not even a download: nothing starts before the confirmation


def test_the_prompt_names_the_backup_and_the_domain(box: Box) -> None:
    result = box.run(BACKUP, stdin="no\n")

    assert BACKUP in result.stdout
    assert DOMAIN in result.stdout


def test_a_named_backup_is_recovered_into_the_live_stack_and_checked(box: Box) -> None:
    result = box.run(BACKUP, "--yes", HEALTH_WAIT="0")

    assert result.returncode == 0, result.stderr
    assert f"RECOVERY OK prod/{BACKUP}" in result.stdout
    assert {u.rsplit("/", 1)[0] for u in box.downloads()} == {f"s3://vtt-backups-{ACCOUNT}/prod/{BACKUP}"}
    composes = [c for c in box.calls if c.startswith("compose ")]
    assert composes
    assert all(c.startswith("compose -f compose.prod.yml --env-file .env --env-file .release.env ") for c in composes)
    assert "vtt-restore" not in "\n".join(box.calls)


def test_the_domain_typed_at_the_prompt_is_enough_instead_of_yes(box: Box) -> None:
    result = box.run(BACKUP, stdin=f"{DOMAIN}\n", HEALTH_WAIT="0")

    assert result.returncode == 0, result.stderr
    assert f"RECOVERY OK prod/{BACKUP}" in result.stdout


def test_the_server_is_stopped_before_the_clean_restore_and_started_after_it(box: Box) -> None:
    box.run(BACKUP, "--yes", HEALTH_WAIT="0")

    db_up = box.index(" up -d --wait --wait-timeout 120 db")  # the database must be running to restore into
    stop, restore, up, health = (box.index(n) for n in (" stop server", "pg_restore", " up -d --remove", "exec -T server"))
    assert db_up < restore
    assert stop < restore < up < health
    assert "exec -T db pg_restore --clean --if-exists --no-owner --single-transaction -U vtt -d vtt" in box.calls[restore]
    assert box.calls[up].rstrip().endswith("db server")


def test_everything_is_downloaded_and_verified_before_production_is_stopped(box: Box) -> None:
    box.run(BACKUP, "--yes", HEALTH_WAIT="0")

    last_download = max(i for i, c in enumerate(box.calls) if "s3 cp" in c)
    assert last_download < box.index(" stop server")


@pytest.mark.parametrize("name", ["20261203T030000Z", "20200101T000000Z"])
def test_an_unfinished_or_missing_backup_is_refused_before_production_is_touched(box: Box, name: str) -> None:
    result = box.run(name, "--yes", HEALTH_WAIT="0")

    assert result.returncode != 0
    assert not any(" stop " in c or "pg_restore" in c for c in box.calls)


def test_a_corrupt_download_fails_the_checksum_and_production_keeps_running(box: Box) -> None:
    result = box.run(BACKUP, "--yes", STUB_CORRUPT="1", HEALTH_WAIT="0")

    assert result.returncode != 0
    assert "RECOVERY FAILED" in result.stderr
    assert not any(" stop " in c or "pg_restore" in c for c in box.calls)


def test_production_that_was_never_deployed_is_refused(box: Box) -> None:
    (box.dir / ".release.env").unlink()

    result = box.run(BACKUP, "--yes", HEALTH_WAIT="0")

    assert result.returncode != 0
    assert box.calls == []
