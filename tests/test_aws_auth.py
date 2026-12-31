"""aws-auth.sh: how the box's host scripts sign in to AWS: the EC2 instance role, or (on Lightsail, which has none) keys.

Bead vtt-lightsail. The scripts run against a stub docker that records its arguments and the AWS key id it was handed.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, write_executable

KEYS = "VTT_AWS_AUTH=keys\nOPS_AWS_ACCESS_KEY_ID=AKIDEXAMPLE\nOPS_AWS_SECRET_ACCESS_KEY=ops/secret+example=\n"
SHOW = '. ./aws-auth.sh; aws_auth .env && echo "id=${AWS_ACCESS_KEY_ID-unset} secret=${AWS_SECRET_ACCESS_KEY-unset}"'
STUB_DOCKER = """#!/bin/sh
echo "key=${AWS_ACCESS_KEY_ID-unset} $*" >> "$LOG"
case "$*" in
  *" ps -q db"*) echo dbid ;;
  *pg_dump*) echo PGDMP ;;
  *"sts get-caller-identity"*) echo 111111111111 ;;
esac
"""


class Box:
    """A throwaway stack directory holding the host scripts, a .env and a stub docker."""

    def __init__(self, root: Path) -> None:
        self.dir = root / "stack"
        self.dir.mkdir()
        for name in (
            "aws-auth.sh",
            "backup-lib.sh",
            "backup-prod.sh",
            "monitor.sh",
            "restore-prod-backup.sh",
            "table-counts.sql",
        ):
            shutil.copy(AWS_TEST_DIR / name, self.dir)
        (self.dir / ".release.env").write_text("VTT_SERVER_TAG=0.5.0-local\n")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        write_executable(bin_dir / "docker", STUB_DOCKER)
        self.log = root / "docker.log"
        self.log.write_text("")
        clean = {k: v for k, v in os.environ.items() if not k.startswith("AWS_")}
        self.env = {**clean, "PATH": f"{bin_dir}:{os.environ['PATH']}", "LOG": str(self.log)}

    def run(self, *command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(command, cwd=self.dir, capture_output=True, text=True, env=self.env, check=False)

    def set_env(self, text: str) -> None:
        (self.dir / ".env").write_text(text)

    def aws_calls(self) -> list[str]:
        """The recorded docker calls that run the AWS CLI."""
        return [call for call in self.log.read_text().splitlines() if "amazon/aws-cli" in call]


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


@pytest.mark.parametrize("text", [None, "", "VTT_AWS_AUTH=\n", "VTT_AWS_AUTH=role\n"])
def test_a_box_that_says_nothing_or_role_uses_the_instance_role(box: Box, text: str | None) -> None:
    """The live EC2 box has no such line: nothing may change for it."""
    if text is not None:
        box.set_env(text)

    assert box.run("sh", "-euc", SHOW).stdout == "id=unset secret=unset\n"


def test_keys_mode_hands_the_ops_keys_to_the_cli_and_the_last_line_wins(box: Box) -> None:
    box.set_env("OPS_AWS_ACCESS_KEY_ID=OLD\n" + KEYS)

    assert box.run("sh", "-euc", SHOW).stdout == "id=AKIDEXAMPLE secret=ops/secret+example=\n"


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("VTT_AWS_AUTH=keys\n", "OPS_AWS_ACCESS_KEY_ID"),
        ("VTT_AWS_AUTH=keys\nOPS_AWS_ACCESS_KEY_ID=A\nOPS_AWS_SECRET_ACCESS_KEY=\n", "OPS_AWS_SECRET_ACCESS_KEY"),
        ("VTT_AWS_AUTH=key\n", "VTT_AWS_AUTH"),
    ],
)
def test_keys_mode_without_its_keys_is_an_error_not_a_quiet_fall_back(box: Box, text: str, said: str) -> None:
    """A Lightsail server's metadata service answers with a role of AWS's own: falling back would use the wrong account."""
    box.set_env(text)

    result = box.run("sh", "-euc", SHOW)

    assert result.returncode != 0
    assert said in result.stderr


@pytest.mark.parametrize("script", ["backup-prod.sh", "restore-prod-backup.sh", "monitor.sh"])
def test_each_host_script_passes_the_keys_on_by_name_never_on_a_command_line(box: Box, script: str) -> None:
    box.set_env(KEYS)

    box.run(f"./{script}")

    assert box.aws_calls(), script
    for call in box.aws_calls():
        assert call.startswith("key=AKIDEXAMPLE "), call
        assert re.search(r"-e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY ", call), call
        assert "ops/secret" not in call  # `ps` shows a command line to every user on the host


@pytest.mark.parametrize("script", ["backup-prod.sh", "restore-prod-backup.sh", "monitor.sh"])
def test_each_host_script_refuses_to_run_half_configured(box: Box, script: str) -> None:
    box.set_env("VTT_AWS_AUTH=keys\n")

    result = box.run(f"./{script}")

    assert result.returncode != 0
    assert "OPS_AWS_ACCESS_KEY_ID" in result.stderr
    assert box.aws_calls() == []


def test_a_backup_without_its_keys_is_recorded_as_failed_so_the_alarm_fires(box: Box) -> None:
    box.set_env("VTT_AWS_AUTH=keys\n")

    box.run("./backup-prod.sh")

    assert (box.dir / "backup-state" / "last-failure").exists()


def test_the_cli_runs_from_an_image_pinned_once_that_can_reach_the_instance_role() -> None:
    text = (AWS_TEST_DIR / "aws-auth.sh").read_text()

    assert re.search(r"^AWSCLI_IMAGE=amazon/aws-cli:\d+\.\d+\.\d+ ", text, flags=re.MULTILINE), (
        "an exact version, never latest"
    )
    assert "--network host" in text, "host network: the CLI reads the role as the host, untouched by imds-guard.sh"
    assert '--user "$(id -u):$(id -g)"' in text
    for name in ("backup-prod.sh", "backup-lib.sh", "monitor.sh"):
        assert "amazon/aws-cli" not in (AWS_TEST_DIR / name).read_text(), name


def test_deploy_ships_it() -> None:
    stack_files = re.search(r'STACK_FILES="([^"]*)"', (AWS_TEST_DIR / "deploy.sh").read_text())

    assert stack_files
    assert "aws-auth.sh" in stack_files.group(1).split()
