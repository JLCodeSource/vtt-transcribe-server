"""deploy/aws-test/deploy.sh runs harden-host.sh on the box, with the SSH CIDR the operator passes in the environment.

deploy.sh is run here against fake `ssh` and `scp` that record what they are asked to do.
"""

import os
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR

CIDR = "203.0.113.4/32"  # documentation address (RFC 5737)
HARDENING_FILES = ("harden-host.sh", "docker-daemon.json", "20auto-upgrades", "fail2ban-sshd.local")


class Deploy:
    """deploy.sh run against fake ssh/scp. Each recorded call is one entry (a remote script spans several lines)."""

    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path
        self.log = tmp_path / "calls.log"
        self.bindir = tmp_path / "bin"
        self.bindir.mkdir()
        for name in ("ssh", "scp"):
            fake = self.bindir / name
            fake.write_text(f'#!/bin/sh\nprintf \'%s\\0\' "{name} $*" >> "{self.log}"\n')
            fake.chmod(0o755)

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        path = f"{self.bindir}{os.pathsep}{os.environ['PATH']}"
        return subprocess.run(
            [str(AWS_TEST_DIR / "deploy.sh"), "box.example.test", "/nonexistent/key"],
            capture_output=True,
            text=True,
            env={"PATH": path, "HOME": str(self.home), **env},
            check=False,
        )

    def calls(self, program: str) -> list[str]:
        entries = self.log.read_text().split("\0") if self.log.exists() else []
        return [entry for entry in entries if entry.startswith(program)]


@pytest.fixture
def deploy(tmp_path: Path) -> Deploy:
    return Deploy(tmp_path)


def test_it_refuses_to_deploy_without_the_ssh_cidr_and_touches_nothing(deploy: Deploy) -> None:
    result = deploy.run()

    assert result.returncode != 0
    assert "SSH_CIDR" in result.stderr
    assert deploy.calls("") == []


def test_it_copies_the_hardening_files_to_the_box(deploy: Deploy) -> None:
    deploy.run(SSH_CIDR=CIDR)

    scp = deploy.calls("scp")[0]
    for name in HARDENING_FILES:
        assert f"/{name}" in scp


def test_it_hardens_the_host_with_the_cidr_before_the_stack_is_updated(deploy: Deploy) -> None:
    deploy.run(SSH_CIDR=CIDR)

    remote = next(call for call in deploy.calls("ssh") if "harden-host.sh" in call)
    assert f"sudo ./harden-host.sh '{CIDR}'" in remote
    assert remote.index("harden-host.sh") < remote.index("./update.sh")
