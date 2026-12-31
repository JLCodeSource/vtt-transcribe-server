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
    ("check_prod_smtp", "env_value PROD_SMTP_HOST"),
    ("check_prod_oauth", "check_prod_oauth"),
    ("check_maintenance", 'check_maintenance prod "$(env_value VTT_MAINTENANCE_PROD)" "$(env_value VTT_MAINTENANCE)"'),
    ("check_maintenance", 'check_maintenance edge "$(env_value VTT_MAINTENANCE_EDGE)" "$(env_value VTT_MAINTENANCE)"'),
    ("check_maintenance", "docker compose -f compose.yml exec -T caddy printenv VTT_MAINTENANCE_PROD"),
    ("check_maintenance", "docker compose -f compose.yml exec -T caddy printenv VTT_MAINTENANCE_EDGE"),
    ("check_prod_images", 'docker compose -f compose.prod.yml --env-file .env --env-file "$RELEASE_ENV" config --images'),
    ("check_user_data_off_root", "findmnt -n -o TARGET --target /srv/vtt-pgdata/pgdata"),
    ("check_user_data_off_root", "docker volume ls -q"),
    ("check_user_data_off_root", "-type f -mmin +1440"),
    ("check_prod_admin", 'docker exec "$PROD_SERVER" python -m vtt_server.manage list'),
    ("check_imds_guard", "sudo iptables -S DOCKER-USER"),
    ("check_imds_guard", "sudo iptables -S VTT-IMDS"),
]


@pytest.mark.parametrize(("check", "probe"), PROBES)
def test_each_hardening_check_is_run_on_the_box_with_its_probe(check: str, probe: str) -> None:
    assert check in AUDIT_BOX
    assert probe in AUDIT_BOX


@pytest.mark.parametrize(
    "name",
    [
        "audit-box.sh",
        "audit-lib.sh",
        "deploy.sh",
        "harden-host.sh",
        "make-env.sh",
        "update.sh",
        "update-prod.sh",
        "backup-prod.sh",
        "restore-prod-backup.sh",
        "recover-prod.sh",
        "backup-lib.sh",
    ],
)
def test_the_deploy_scripts_parse_as_posix_sh(name: str) -> None:
    """Every script deploy.sh ships runs on the box (some under `sh -s` or sudo): a syntax error there only shows live."""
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


@pytest.mark.parametrize(
    "key",
    [
        "PROD_SECRET_KEY",
        "PROD_SESSION_SECRET",
        "PROD_ENCRYPTION_KEY",
        "PROD_POSTGRES_PASSWORD",
        "PROD_SMTP_PASSWORD",
        "PROD_GOOGLE_CLIENT_SECRET",
        "PROD_GITHUB_CLIENT_SECRET",
        "PROD_MEDIA_AWS_SECRET_ACCESS_KEY",
        "OPS_AWS_SECRET_ACCESS_KEY",
    ],
)
def test_the_image_leak_check_covers_the_production_secrets(key: str) -> None:
    assert key in AUDIT_BOX


def test_the_modes_check_covers_the_production_files() -> None:
    stat_line = next(line for line in AUDIT_BOX.splitlines() if line.lstrip().startswith("stat -c '%a %n' .env"))

    for name in ('"$RELEASE_ENV"', "compose.prod.yml", "update-prod.sh", "prod-release.env"):
        assert name in stat_line.split(), name


def test_the_audit_reads_the_shipped_tag_until_production_has_applied_one() -> None:
    """Before production's first run there is no .release.env: compose and stat must not be pointed at a missing file."""
    assert "RELEASE_ENV=.release.env" in AUDIT_BOX
    assert '[ -f "$RELEASE_ENV" ] || RELEASE_ENV=prod-release.env' in AUDIT_BOX
    assert '--env-file "$RELEASE_ENV"' in AUDIT_BOX
    assert "--env-file .release.env" not in AUDIT_BOX


def test_no_box_command_reads_the_script_from_stdin() -> None:
    """audit.sh feeds this script to `sh -s` on stdin: a docker exec without </dev/null swallows the rest of it.

    Seen live: the maintenance check's `docker compose exec` ate part of the script, sh stopped with "Unterminated
    quoted string", and the checks after it silently never ran.
    """
    readers = [line for line in AUDIT_BOX.splitlines() if re.search(r"\bdocker\b.*\bexec\b", line)]
    assert readers, "expected the maintenance check's docker compose exec"
    for line in readers:
        assert re.search(r"<\s*/dev/null", line), line


def test_the_oauth_probe_reads_the_secrets_but_never_prints_them() -> None:
    """The client secrets are read only to test for presence: an audit log that carried one would leak it."""
    lines = AUDIT_BOX.splitlines()
    reads = [line for line in lines if 'env_value "PROD_' in line and "CLIENT_SECRET" in line]
    assert reads, "expected the OAuth probe to read PROD_<PROVIDER>_CLIENT_SECRET with env_value"
    for line in (line for line in lines if "CLIENT_SECRET" in line):
        assert not re.search(r"\b(echo|printf)\b", line), line
