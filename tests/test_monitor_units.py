"""The systemd units that run monitor.sh every 5 minutes, and deploy.sh shipping and enabling them."""

import re

from tests import AWS_TEST_DIR

SERVICE = (AWS_TEST_DIR / "vtt-monitor.service").read_text()
TIMER = (AWS_TEST_DIR / "vtt-monitor.timer").read_text()
DEPLOY = (AWS_TEST_DIR / "deploy.sh").read_text()


def test_the_service_runs_monitor_sh_once_as_the_ubuntu_user() -> None:
    assert "Type=oneshot" in SERVICE
    assert "User=ubuntu" in SERVICE
    assert "ExecStart=/home/ubuntu/vtt-edge/monitor.sh" in SERVICE


def test_the_service_waits_for_docker_because_the_aws_cli_is_a_container() -> None:
    assert re.search(r"After=.*docker\.service", SERVICE)


def test_the_service_is_time_boxed_so_a_hung_pull_cannot_stack_runs() -> None:
    assert re.search(r"TimeoutStartSec=\d+", SERVICE)


def test_the_timer_fires_every_5_minutes_to_match_the_alarm_period() -> None:
    assert "OnUnitActiveSec=5min" in TIMER
    assert "OnBootSec=" in TIMER
    assert "WantedBy=timers.target" in TIMER


def test_deploy_ships_and_enables_the_monitor() -> None:
    stack = re.search(r'STACK_FILES="([^"]*)"', DEPLOY)
    assert stack
    for name in ("monitor.sh", "vtt-monitor.service", "vtt-monitor.timer"):
        assert name in stack.group(1).split()
    assert "chmod +x" in DEPLOY
    assert "monitor.sh" in DEPLOY.split("chmod +x")[1].splitlines()[0]
    assert "systemctl enable --now vtt-monitor.timer" in DEPLOY
