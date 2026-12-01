"""The box's versioned hardening config (deploy/aws-test): Docker log rotation, unattended-upgrades, fail2ban."""

import json

from tests import AWS_TEST_DIR


def test_docker_daemon_rotates_json_file_logs() -> None:
    config = json.loads((AWS_TEST_DIR / "docker-daemon.json").read_text())

    assert config["log-driver"] == "json-file"
    assert config["log-opts"]["max-size"] == "10m"
    assert config["log-opts"]["max-file"] == "3"


def test_unattended_upgrades_refresh_and_upgrade_daily() -> None:
    lines = (AWS_TEST_DIR / "20auto-upgrades").read_text().splitlines()

    assert 'APT::Periodic::Update-Package-Lists "1";' in lines
    assert 'APT::Periodic::Unattended-Upgrade "1";' in lines


def test_fail2ban_watches_sshd_through_the_journal() -> None:
    """Ubuntu 24.04 logs sshd to the journal only (no auth.log), so the jail needs the systemd backend."""
    jail = [line.strip() for line in (AWS_TEST_DIR / "fail2ban-sshd.local").read_text().splitlines()]

    assert "[sshd]" in jail
    assert "enabled = true" in jail
    assert "backend = systemd" in jail
