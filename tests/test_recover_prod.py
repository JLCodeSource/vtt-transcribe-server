"""recover-prod.sh: restore a named backup into the LIVE production stack, behind an explicit confirmation (bead
vtt-backup-prod-recovery).

docker is a stub that records its arguments and plays aws (downloads write small fake backup files into the mounted
directory), pg_restore, psql and the server's health check, so the tests need neither Docker nor AWS.
"""

import os
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, write_executable

SCRIPT = AWS_TEST_DIR / "recover-prod.sh"
DOMAIN = "vtt-transcribe.co.uk"
BACKUP = "20261202T030000Z"
STUB_DOCKER = """#!/bin/sh
echo "$*" >> "$LOG"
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
        full_env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "LOG": str(self.log), **env}
        return subprocess.run(
            [str(self.dir / "recover-prod.sh"), *args],
            input=stdin,
            capture_output=True,
            text=True,
            env=full_env,
            check=False,
        )

    @property
    def calls(self) -> list[str]:
        return self.log.read_text().splitlines()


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
