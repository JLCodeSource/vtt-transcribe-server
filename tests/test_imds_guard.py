"""deploy/aws-test/imds-guard.sh: of all the containers on the box, only production's server may reach the instance role.

The metadata hop limit is 2 so the bridged production server can use the role (S3 media). Edge runs the latest `main`
and serves test users: it, Caddy, Mailpit and the database must not get the role's credentials. The guard drops their
traffic to 169.254.169.254 in Docker's DOCKER-USER chain. Run here against a fake `iptables` that records its calls.
"""

import os
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, RECORD_CALL, write_executable

SCRIPT = AWS_TEST_DIR / "imds-guard.sh"
UNIT = (AWS_TEST_DIR / "vtt-imds-guard.service").read_text()
JUMP = "iptables -I DOCKER-USER 1 -d 169.254.169.254/32 -j VTT-IMDS"


def run(tmp_path: Path, *, installed: bool) -> list[str]:
    """Run the guard; `installed` = the chains and the jump already exist (a re-run). Returns the iptables calls."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    # -N fails for an existing chain and -C succeeds for an existing rule, as in iptables
    exists = "exit 0" if installed else "exit 1"
    write_executable(
        bindir / "iptables",
        f'#!/bin/sh\n{RECORD_CALL}case "$1" in -N) {"exit 1" if installed else "exit 0"} ;; -C) {exists} ;; esac\n',
    )
    log = tmp_path / "calls.log"
    log.unlink(missing_ok=True)
    env = {"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "FAKE_LOG": str(log)}
    result = subprocess.run([str(SCRIPT)], capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stderr
    return log.read_text().splitlines() if log.exists() else []


def test_only_the_production_servers_addresses_pass_and_everything_else_is_dropped(tmp_path: Path) -> None:
    calls = run(tmp_path, installed=False)
    chain = [call for call in calls if call.startswith("iptables -A VTT-IMDS")]

    assert chain == [
        "iptables -A VTT-IMDS -s 172.31.41.20/32 -j RETURN",
        "iptables -A VTT-IMDS -s 172.31.42.20/32 -j RETURN",
        "iptables -A VTT-IMDS -j DROP",
    ]
    assert JUMP in calls
    assert calls.index(JUMP) > calls.index("iptables -A VTT-IMDS -j DROP")  # never a jump into a half-built chain


def test_a_rerun_rebuilds_the_chain_and_adds_no_second_jump(tmp_path: Path) -> None:
    calls = run(tmp_path, installed=True)

    assert "iptables -F VTT-IMDS" in calls
    assert JUMP not in calls
    assert calls.count("iptables -A VTT-IMDS -j DROP") == 1


@pytest.mark.parametrize(
    "line",
    ["Before=docker.service", "Type=oneshot", "RemainAfterExit=yes", "ExecStart=/usr/local/sbin/vtt-imds-guard",
     "WantedBy=multi-user.target"],
)  # fmt: skip
def test_the_unit_applies_the_guard_at_boot_before_any_container_starts(line: str) -> None:
    assert line in UNIT.splitlines()
