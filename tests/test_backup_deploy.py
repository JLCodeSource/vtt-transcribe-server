"""The nightly backup is shipped by deploy.sh, run by a systemd timer, and watched by the audit (bead vtt-o7j)."""

import re

import pytest

from tests import AWS_TEST_DIR

DEPLOY = (AWS_TEST_DIR / "deploy.sh").read_text()
AUDIT_BOX = (AWS_TEST_DIR / "audit-box.sh").read_text()


def unit(name: str) -> str:
    return (AWS_TEST_DIR / name).read_text()


@pytest.mark.parametrize(
    "name",
    [
        "backup-prod.sh",
        "restore-prod-backup.sh",
        "recover-prod.sh",
        "backup-lib.sh",
        "compose.restore.yml",
        "table-counts.sql",
        "vtt-edge-backup.service",
        "vtt-edge-backup.timer",
    ],
)
def test_deploy_ships_every_backup_file(name: str) -> None:
    stack_files = re.search(r'STACK_FILES="([^"]*)"', DEPLOY)

    assert stack_files
    assert name in stack_files.group(1).split()


def test_deploy_makes_the_backup_scripts_executable_and_enables_the_timer() -> None:
    assert re.search(r"chmod \+x .*backup-prod\.sh", DEPLOY)
    assert re.search(r"chmod \+x .*restore-prod-backup\.sh", DEPLOY)
    assert re.search(r"chmod \+x .*recover-prod\.sh", DEPLOY)
    assert re.search(r"chmod \+x .*backup-lib\.sh", DEPLOY)
    assert "vtt-edge-backup.service vtt-edge-backup.timer /etc/systemd/system/" in DEPLOY
    assert "systemctl enable --now vtt-edge-backup.timer" in DEPLOY


def test_the_service_runs_the_backup_as_the_deploy_user_from_the_stack_directory() -> None:
    service = unit("vtt-edge-backup.service")

    assert "Type=oneshot" in service
    assert "User=ubuntu" in service
    assert "WorkingDirectory=/home/ubuntu/vtt-edge" in service
    assert "ExecStart=/home/ubuntu/vtt-edge/backup-prod.sh" in service
    assert "docker.service" in service
    assert re.search(r"TimeoutStartSec=\d+", service)


def test_the_timer_runs_nightly_and_catches_up_after_downtime() -> None:
    timer = unit("vtt-edge-backup.timer")

    assert re.search(r"OnCalendar=\*-\*-\* \d\d:\d\d:\d\d UTC", timer)
    assert "Persistent=true" in timer
    assert "RandomizedDelaySec" in timer
    assert "WantedBy=timers.target" in timer


def test_the_audit_checks_that_the_backup_timer_is_active() -> None:
    assert "systemctl is-active vtt-edge-backup.timer" in AUDIT_BOX
    assert re.search(r'verdict backup-timer .*"\$\(\[ "\$\w+" = active \]', AUDIT_BOX)


@pytest.mark.parametrize("name", ["restore-prod-backup.sh", "recover-prod.sh"])
def test_the_restore_scripts_source_the_shared_backup_library(name: str) -> None:
    """Listing, downloading and verifying a backup is one library, not a copy in each script."""
    script = unit(name)

    assert re.search(r"^\. \./backup-lib\.sh$", script, flags=re.MULTILINE)
    assert "s3 ls" not in script
    assert "sha256sum -c" not in script
