"""recover-prod.sh: restore a named backup into the LIVE production stack, behind an explicit confirmation (bead
vtt-backup-prod-recovery).

docker is a stub that records its arguments and plays aws (downloads write small fake backup files into the mounted
directory), pg_restore, psql and the server's health check, so the tests need neither Docker nor AWS.
"""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests import (
    AWS_TEST_DIR,
    BACKUP_ACCOUNT,
    PROD_COMPOSE,
    run_with_stub_bin,
    s3_downloads,
    stub_backup_docker,
    write_executable,
)

SCRIPT = AWS_TEST_DIR / "recover-prod.sh"
DOMAIN = "vtt-transcribe.co.uk"
BACKUP = "20261202T030000Z"
ACCOUNT = BACKUP_ACCOUNT
STUB_DOCKER = stub_backup_docker(
    '  *pg_dump*) [ -z "${STUB_DUMP_FAIL:-}" ] || exit 1; echo LIVE-DUMP ;;\n'
    '  *"exec -T server"*) [ -z "${STUB_HEALTH_FAIL:-}" ] || exit 1 ;;\n'
)


class Box:
    """A throwaway stack directory with the script, a release file and a stub docker."""

    def __init__(self, root: Path) -> None:
        self.dir = root / "stack"
        self.dir.mkdir()
        write_executable(self.dir / "recover-prod.sh", SCRIPT.read_text())
        (self.dir / ".env").write_text("PROD_POSTGRES_PASSWORD=x\n")
        (self.dir / ".release.env").write_text("VTT_SERVER_TAG=0.4.0\n")
        (self.dir / "backup-lib.sh").write_text((AWS_TEST_DIR / "backup-lib.sh").read_text())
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
        return s3_downloads(self.calls)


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


def test_a_backup_without_the_core_tables_is_refused_before_production_is_touched(box: Box) -> None:
    result = box.run(BACKUP, "--yes", STUB_TABLES="api_keys|0\\n", HEALTH_WAIT="0")

    assert result.returncode != 0
    assert "users" in result.stderr
    assert not any(" stop " in c or "pg_restore" in c for c in box.calls)


def test_a_failing_pg_restore_leaves_the_server_stopped_and_says_how_to_start_it(box: Box) -> None:
    result = box.run(BACKUP, "--yes", STUB_RESTORE_FAIL="1", HEALTH_WAIT="0")

    assert result.returncode != 0
    assert "RECOVERY FAILED while restoring the dump" in result.stderr
    assert "STOPPED" in result.stderr
    assert "unchanged" in result.stderr  # --single-transaction: a failed restore rolls back
    assert not any(" up -d --remove" in c for c in box.calls)


def test_restored_row_counts_that_differ_from_the_backup_fail_and_the_server_stays_stopped(box: Box) -> None:
    result = box.run(BACKUP, "--yes", STUB_RESTORED="api_keys|0\\ntranscription_jobs|2\\nusers|2\\n", HEALTH_WAIT="0")

    assert result.returncode != 0
    assert "users" in result.stderr
    assert "STOPPED" in result.stderr
    assert not any(" up -d --remove" in c for c in box.calls)


def test_a_table_the_backup_does_not_know_does_not_fail_the_counts(box: Box) -> None:
    """--clean drops what the dump holds; a newer table the dump never had (a later release) is simply left alone."""
    result = box.run(
        BACKUP, "--yes", STUB_RESTORED="api_keys|0\\nnewer_table|9\\ntranscription_jobs|2\\nusers|3\\n", HEALTH_WAIT="0"
    )

    assert result.returncode == 0, result.stderr


def test_an_unhealthy_server_after_the_restore_fails(box: Box) -> None:
    result = box.run(BACKUP, "--yes", STUB_HEALTH_FAIL="1", HEALTH_WAIT="0")

    assert result.returncode != 0
    assert "not healthy" in result.stderr
    assert len([c for c in box.calls if "exec -T server" in c]) > 1  # it retried


def test_a_backup_from_before_the_move_is_verified_but_its_files_are_not_restored(box: Box) -> None:
    result = box.run(BACKUP, "--yes", STUB_OLD_FORMAT="1", HEALTH_WAIT="0")

    assert result.returncode == 0, result.stderr
    assert "files.tar.gz" in [u.rsplit("/", 1)[1] for u in box.downloads()]
    assert "files.tar.gz" in result.stdout
    assert "not restored" in result.stdout
    assert not any("tar " in c or "/jobs" in c for c in box.calls)  # uploads are in the media bucket, not the volumes


def test_a_current_backup_is_the_database_only_and_says_so(box: Box) -> None:
    result = box.run(BACKUP, "--yes", HEALTH_WAIT="0")

    fetched = [u.rsplit("/", 1)[1] for u in box.downloads()]
    assert sorted(fetched[1:]) == ["db.dump", "tables.txt"]
    assert "files.tar.gz" not in result.stdout
    assert "media bucket" in result.stdout  # the reminder of what a recovery does not cover


def test_the_confirmation_domain_is_the_one_production_serves() -> None:
    compose = yaml.safe_load(PROD_COMPOSE.read_text())
    public_url = compose["services"]["server"]["environment"]["VTT_PUBLIC_URL"]

    assert public_url == f"https://{DOMAIN}"
    assert f"PROD_DOMAIN={DOMAIN}\n" in SCRIPT.read_text()


def test_the_runbook_documents_the_recovery_and_what_a_backup_does_not_cover() -> None:
    docs = (AWS_TEST_DIR.parent.parent / "docs" / "AWS_EDGE.md").read_text()
    section = docs[docs.index("### Recovering production") :].split("\n## ", 1)[0]

    assert "./recover-prod.sh" in section
    assert "--yes" in section
    assert "does not cover" in section
    assert "media bucket" in section
    assert "pg_restore --clean --if-exists --no-owner -U vtt -d vtt" not in docs  # the manual steps are replaced


def safety_dumps(box: Box) -> list[Path]:
    return sorted((box.dir / "recovery").glob("pre-recovery-*.dump"))


def test_the_live_database_is_dumped_after_the_stop_and_before_the_restore(box: Box) -> None:
    result = box.run(BACKUP, "--yes", HEALTH_WAIT="0")

    assert result.returncode == 0, result.stderr
    assert box.index(" stop server") < box.index("exec -T db pg_dump -U vtt -Fc vtt") < box.index("pg_restore")
    (dump,) = safety_dumps(box)
    assert re.fullmatch(r"pre-recovery-\d{8}T\d{6}Z\.dump", dump.name)
    assert dump.read_text() == "LIVE-DUMP\n"  # on the host, outside any container
    assert str(dump.relative_to(box.dir)) in result.stdout


def test_the_safety_dump_is_private_to_the_user(box: Box) -> None:
    box.run(BACKUP, "--yes", HEALTH_WAIT="0")

    (dump,) = safety_dumps(box)
    assert dump.stat().st_mode & 0o777 == 0o600
    assert (box.dir / "recovery").stat().st_mode & 0o077 == 0


def test_with_yes_a_failed_safety_dump_stops_the_recovery_with_the_server_stopped(box: Box) -> None:
    result = box.run(BACKUP, "--yes", STUB_DUMP_FAIL="1", HEALTH_WAIT="0")

    assert result.returncode != 0
    assert "RECOVERY FAILED while dumping the live database" in result.stderr
    assert "STOPPED" in result.stderr
    assert not any("pg_restore" in c for c in box.calls)
    assert safety_dumps(box) == []  # no empty file left to be mistaken for a dump


def test_interactively_a_failed_safety_dump_needs_the_domain_typed_a_second_time(box: Box) -> None:
    result = box.run(BACKUP, stdin=f"{DOMAIN}\n{DOMAIN}\n", STUB_DUMP_FAIL="1", HEALTH_WAIT="0")

    assert result.returncode == 0, result.stderr
    assert "could not be dumped" in result.stdout
    assert any("pg_restore" in c for c in box.calls)


@pytest.mark.parametrize("second", ["", "yes\n", "no\n"])
def test_interactively_a_failed_safety_dump_without_the_second_confirmation_stops(box: Box, second: str) -> None:
    result = box.run(BACKUP, stdin=f"{DOMAIN}\n{second}", STUB_DUMP_FAIL="1", HEALTH_WAIT="0")

    assert result.returncode != 0
    assert "STOPPED" in result.stderr
    assert not any("pg_restore" in c for c in box.calls)
