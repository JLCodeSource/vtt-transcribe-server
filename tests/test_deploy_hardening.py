"""deploy/aws-test/deploy.sh runs harden-host.sh on the box with no address (the security group is the IP allow-list).

deploy.sh is run here against fake `ssh` and `scp` that record what they are asked to do, and a fake audit.sh beside
a copy of it (the real audit would scan the network). Bead vtt-edge-audit-in-smoke: deploy.sh ends by running the audit.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, HARDENING_FILES, write_executable


class Deploy:
    """deploy.sh run against fake ssh/scp. Each recorded call is one entry (a remote script spans several lines)."""

    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path
        self.log = tmp_path / "calls.log"
        self.bindir = tmp_path / "bin"
        self.bindir.mkdir()
        # deploy.sh finds its files and audit.sh next to itself: run a copy beside a fake audit that records its call
        self.deploy_dir = tmp_path / "deploy"
        self.deploy_dir.mkdir()
        shutil.copy(AWS_TEST_DIR / "deploy.sh", self.deploy_dir / "deploy.sh")
        self.audit_output = "PASS ssh: key-only\n"
        self.audit_status = 0
        for name in ("ssh", "scp"):
            self.fake(self.bindir / name)

    def fake(self, path: Path, behaviour: str = "") -> None:
        """Write an executable that records "<name> <args>" as one log entry, then does `behaviour` (shell)."""
        write_executable(path, f'#!/bin/sh\nprintf \'%s\\0\' "{path.name} $*" >> "{self.log}"\n{behaviour}')

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        self.fake(self.deploy_dir / "audit.sh", f"cat <<'EOF'\n{self.audit_output}EOF\nexit {self.audit_status}\n")
        path = f"{self.bindir}{os.pathsep}{os.environ['PATH']}"
        return subprocess.run(
            [str(self.deploy_dir / "deploy.sh"), "box.example.test", "/nonexistent/key"],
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


def remote_script(deploy: Deploy) -> str:
    """The script deploy.sh runs on the box, as one recorded ssh call (the calls before it only prepare the folder)."""
    return next(call for call in deploy.calls("ssh") if "make-env.sh" in call)


def test_it_copies_the_hardening_files_to_the_box(deploy: Deploy) -> None:
    deploy.run()

    scp = deploy.calls("scp")[0]
    for name in HARDENING_FILES:
        assert f"/{name}" in scp


def test_it_hardens_the_host_with_no_address_before_the_stack_is_updated(deploy: Deploy) -> None:
    """The security group is the only IP allow-list: the box is told no address, so a changed IP cannot lock it out."""
    deploy.run()

    remote = remote_script(deploy)
    assert "sudo ./harden-host.sh\n" in remote
    assert "CIDR" not in remote
    assert remote.index("harden-host.sh") < remote.index("./update.sh")


def make_env_call(deploy: Deploy) -> str:
    return next(line for line in remote_script(deploy).splitlines() if line.startswith("./make-env.sh"))


def test_links_use_the_public_edge_hostname_while_ssh_keeps_the_target_you_gave(deploy: Deploy) -> None:
    """`deploy.sh <ip>` reaches the box by ssh, but the .env links must name the HTTPS hostname, never the address."""
    deploy.run()

    assert make_env_call(deploy) == "./make-env.sh edge.vtt-transcribe.co.uk ."
    assert any("ubuntu@box.example.test" in call for call in deploy.calls("ssh"))


def test_the_public_hostname_can_be_overridden(deploy: Deploy) -> None:
    deploy.run(PUBLIC_HOST="edge.example.test")

    assert make_env_call(deploy) == "./make-env.sh edge.example.test ."


def test_it_runs_the_audit_against_the_same_host_and_key_once_the_stack_is_up(deploy: Deploy) -> None:
    result = deploy.run()

    assert result.returncode == 0
    assert deploy.calls("audit.sh") == ["audit.sh box.example.test /nonexistent/key"]
    assert deploy.log.read_text().index("./update.sh") < deploy.log.read_text().index("audit.sh")


def test_a_failing_audit_fails_the_deploy(deploy: Deploy) -> None:
    deploy.audit_output = "PASS ssh: key-only\nFAIL prod-smtp: PROD_SMTP_HOST is not set\n"
    deploy.audit_status = 1

    result = deploy.run()

    assert result.returncode != 0
    assert "audit" in result.stderr


def test_a_failing_audit_is_summarised_by_name_after_its_long_output(deploy: Deploy) -> None:
    """The scan prints dozens of lines: the deploy's last words must say which checks failed, not only that some did."""
    deploy.audit_output = "FAIL banner: no answer\nPASS ssh: key-only\nFAIL prod-smtp: PROD_SMTP_HOST is not set\n"
    deploy.audit_status = 1

    result = deploy.run()

    assert "FAIL banner: no answer" in result.stderr
    assert "FAIL prod-smtp: PROD_SMTP_HOST is not set" in result.stderr
    assert "PASS ssh" not in result.stderr
    assert "DEPLOY_SKIP_AUDIT=1" in result.stderr  # the documented way past a check that is just not configured yet


def test_skipping_the_audit_runs_nothing_and_warns_loudly(deploy: Deploy) -> None:
    deploy.audit_output = "FAIL prod-smtp: PROD_SMTP_HOST is not set\n"
    deploy.audit_status = 1

    result = deploy.run(DEPLOY_SKIP_AUDIT="1")

    assert result.returncode == 0
    assert deploy.calls("audit.sh") == []
    assert "WARNING" in result.stderr
    assert "audit" in result.stderr.lower()
    assert "audit.sh" in result.stderr  # says how to run it by hand


@pytest.mark.parametrize("value", ["0", "", "yes", "true"])
def test_only_the_exact_value_1_skips_the_audit(deploy: Deploy, value: str) -> None:
    """A stray DEPLOY_SKIP_AUDIT=0 (or an empty variable) must not switch the safety net off."""
    deploy.audit_status = 1

    result = deploy.run(DEPLOY_SKIP_AUDIT=value)

    assert result.returncode != 0
    assert len(deploy.calls("audit.sh")) == 1


def test_how_the_box_signs_in_to_aws_reaches_make_env(deploy: Deploy) -> None:
    deploy.run(VTT_AWS_AUTH="keys")

    remote = remote_script(deploy)
    assert "export VTT_AWS_AUTH='keys'\n" in remote
    assert remote.index("export VTT_AWS_AUTH") < remote.index("./make-env.sh")


@pytest.mark.parametrize("value", ["key", "keys'; reboot; '", "ROLE"])
def test_a_mistyped_sign_in_mode_stops_before_the_box_is_touched(deploy: Deploy, value: str) -> None:
    result = deploy.run(VTT_AWS_AUTH=value)

    assert result.returncode != 0
    assert "VTT_AWS_AUTH" in result.stderr
    assert deploy.calls("ssh") == []
