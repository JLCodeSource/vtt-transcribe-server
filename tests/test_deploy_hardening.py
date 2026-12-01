"""deploy/aws-test/deploy.sh runs harden-host.sh on the box with no address (the security group is the IP allow-list).

deploy.sh is run here against fake `ssh` and `scp` that record what they are asked to do.
"""

import os
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, HARDENING_FILES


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


def test_it_copies_the_hardening_files_to_the_box(deploy: Deploy) -> None:
    deploy.run()

    scp = deploy.calls("scp")[0]
    for name in HARDENING_FILES:
        assert f"/{name}" in scp


def test_it_hardens_the_host_with_no_address_before_the_stack_is_updated(deploy: Deploy) -> None:
    """The security group is the only IP allow-list: the box is told no address, so a changed IP cannot lock it out."""
    deploy.run()

    remote = next(call for call in deploy.calls("ssh") if "harden-host.sh" in call)
    assert "sudo ./harden-host.sh\n" in remote
    assert "CIDR" not in remote
    assert remote.index("harden-host.sh") < remote.index("./update.sh")


def make_env_call(deploy: Deploy) -> str:
    remote = next(call for call in deploy.calls("ssh") if "make-env.sh" in call)
    return next(line for line in remote.splitlines() if line.startswith("./make-env.sh"))


def test_links_use_the_public_edge_hostname_while_ssh_keeps_the_target_you_gave(deploy: Deploy) -> None:
    """`deploy.sh <ip>` reaches the box by ssh, but the .env links must name the HTTPS hostname, never the address."""
    deploy.run()

    assert make_env_call(deploy) == "./make-env.sh edge.vtt-transcribe.co.uk ."
    assert any("ubuntu@box.example.test" in call for call in deploy.calls("ssh"))


def test_the_public_hostname_can_be_overridden(deploy: Deploy) -> None:
    deploy.run(PUBLIC_HOST="edge.example.test")

    assert make_env_call(deploy) == "./make-env.sh edge.example.test ."
