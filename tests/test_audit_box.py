"""deploy/aws-test/audit-box.sh wires every hardening check of audit-lib.sh to the probe that feeds it on the box."""

import re
import subprocess

import pytest

from tests import AWS_TEST_DIR

AUDIT_BOX = (AWS_TEST_DIR / "audit-box.sh").read_text()
PROBES = [
    ("check_ufw", "sudo ufw status verbose"),
    ("check_unattended_upgrades", "apt-config dump APT::Periodic"),
    ("check_unattended_upgrades", "systemctl is-active apt-daily-upgrade.timer"),
    ("check_unattended_upgrades", "dpkg-query -W"),
    ("check_fail2ban", "sudo fail2ban-client status"),
    ("check_swap", "swapon --show --noheadings --bytes"),
    ("check_docker_logs", "sudo cat /etc/docker/daemon.json"),
]


@pytest.mark.parametrize(("check", "probe"), PROBES)
def test_each_hardening_check_is_run_on_the_box_with_its_probe(check: str, probe: str) -> None:
    assert check in AUDIT_BOX
    assert probe in AUDIT_BOX


@pytest.mark.parametrize("name", ["audit-box.sh", "audit-lib.sh", "deploy.sh", "harden-host.sh"])
def test_the_deploy_scripts_parse_as_posix_sh(name: str) -> None:
    """audit-box.sh runs under `sh -s` on the box and harden-host.sh under sudo: a syntax error there only shows live."""
    result = subprocess.run(["/bin/sh", "-n", str(AWS_TEST_DIR / name)], capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr


def test_the_ufw_check_gets_its_own_port_list() -> None:
    """The ufw check reads its own list, so a change to the exposure list cannot silently loosen the firewall check."""
    assert 'check_ufw "$AUDIT_UFW_PORTS"' in AUDIT_BOX
    assert ': "${AUDIT_UFW_PORTS:=22 80 443}"' in (AWS_TEST_DIR / "audit-lib.sh").read_text()


@pytest.mark.parametrize("name", ["deploy.sh", "update.sh"])
def test_the_deploy_messages_do_not_point_at_the_closed_edge_port(name: str) -> None:
    """Edge is reached through Caddy: a message offering http://<ip>:8000 sends the operator to a closed port."""
    assert not re.search(r"http://[^\s\"]*:8000", (AWS_TEST_DIR / name).read_text())
