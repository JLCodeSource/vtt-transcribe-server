"""monitor.sh: the on-box check that publishes CloudWatch metrics (disk, backup age, failed updates, heartbeat).

`aws`, `df` and `systemctl` are stubs that record what they were asked, so each alert's input is proven to be published.
"""

import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, write_executable

SCRIPT = AWS_TEST_DIR / "monitor.sh"


class Box:
    """A fake ~/vtt-edge: monitor.sh copied into it (it finds backup-state/ next to itself), plus stub commands."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir()
        self.script = root / "monitor.sh"
        shutil.copy(SCRIPT, self.script)
        shutil.copy(AWS_TEST_DIR / "aws-auth.sh", root)
        self.state = root / "backup-state"
        self.state.mkdir()
        self.marker = self.state / "last-success"
        self.failure = self.state / "last-failure"
        self.calls = root / "aws-calls"
        self.root_percent = 40
        self.data_percent = 10
        self.set_data_volume(mounted=True, percent=10)
        self.set_update_state("active")
        self.set_backup_age_hours(1)
        self.stub("aws", f'echo "$@" >> "{self.calls}"')

    def stub(self, name: str, body: str) -> None:
        write_executable(self.bin / name, f"#!/bin/sh\n{body}\n")

    def set_disk(self, percent: int) -> None:
        self.root_percent = percent
        self._write_df()

    def set_data_volume(self, *, mounted: bool, percent: int = 0) -> None:
        """The PostgreSQL volume: `mountpoint -q` succeeds only when mounted, and df answers for it by its path."""
        self.data_percent = percent
        self.stub("mountpoint", f"exit {0 if mounted else 1}")
        self._write_df()

    def _write_df(self) -> None:
        self.stub(
            "df",
            'case "$2" in\n'
            f'  /srv/vtt-pgdata) printf "Use%%\\n %s%%\\n" {self.data_percent} ;;\n'
            f'  *) printf "Use%%\\n %s%%\\n" {self.root_percent} ;;\nesac',
        )

    def set_update_state(self, state: str) -> None:
        self.stub("systemctl", f"echo {state}; [ {state} = failed ]")

    def set_backup_age_hours(self, hours: float) -> None:
        self.marker.write_text("ok\n")
        then = time.time() - hours * 3600
        os.utime(self.marker, (then, then))

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        self.calls.unlink(missing_ok=True)
        env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "VTT_AWS": str(self.bin / "aws"),
            "VTT_DF": str(self.bin / "df"),
            "VTT_MOUNTPOINT": str(self.bin / "mountpoint"),
            "VTT_SYSTEMCTL": str(self.bin / "systemctl"),
        }
        return subprocess.run([str(self.script), *args], capture_output=True, text=True, env=env, check=False)

    def metrics(self) -> dict[str, float]:
        """{metric name: value} from the put-metric-data calls."""
        text = self.calls.read_text() if self.calls.exists() else ""
        return {m: float(v) for m, v in re.findall(r"MetricName=(\w+),Value=([\d.]+)", text)}


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_a_healthy_box_publishes_its_four_metrics(box: Box) -> None:
    result = box.run()

    assert result.returncode == 0, result.stderr
    metrics = box.metrics()
    assert metrics["DiskUsedPercent"] == 40
    assert 0.9 < metrics["BackupAgeHours"] < 1.1
    assert metrics["UpdateFailed"] == 0
    assert metrics["Heartbeat"] == 1


def test_everything_goes_to_one_namespace_in_the_boxs_region(box: Box) -> None:
    box.run()

    call = box.calls.read_text()
    assert "cloudwatch put-metric-data" in call
    assert "--namespace VTT/Box" in call
    assert "--region eu-west-2" in call


def test_disk_usage_is_the_root_filesystem_percentage(box: Box) -> None:
    box.set_disk(85)

    box.run()

    assert box.metrics()["DiskUsedPercent"] == 85


def test_the_data_volume_has_its_own_metric_separate_from_the_root_filesystem(box: Box) -> None:
    box.set_disk(40)
    box.set_data_volume(mounted=True, percent=83)

    box.run()

    assert box.metrics()["DataVolumeUsedPercent"] == 83
    assert box.metrics()["DiskUsedPercent"] == 40


def test_an_unmounted_data_volume_publishes_nothing_for_it_rather_than_a_fake_zero(box: Box) -> None:
    box.set_data_volume(mounted=False, percent=0)

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert "DataVolumeUsedPercent" not in box.metrics()
    assert box.metrics()["Heartbeat"] == 1, "the other metrics still go out"


def test_backup_age_grows_with_the_marker(box: Box) -> None:
    box.set_backup_age_hours(30)

    box.run()

    assert 29.9 < box.metrics()["BackupAgeHours"] < 30.1


def test_a_missing_backup_marker_reads_as_very_stale(box: Box) -> None:
    box.marker.unlink()

    box.run()

    assert box.metrics()["BackupAgeHours"] >= 999


def test_an_existing_last_failure_marker_reads_as_a_failed_backup_whatever_the_last_success(box: Box) -> None:
    box.failure.write_text("2026-12-02T02:00:00Z dump\n")

    box.run()

    assert box.metrics()["BackupAgeHours"] >= 9999


def test_the_pinned_aws_cli_image_is_the_one_the_backup_script_uses() -> None:
    backup = re.search(r"AWSCLI_IMAGE=(\S+)", (AWS_TEST_DIR / "backup-prod.sh").read_text())
    assert backup
    assert backup.group(1) in SCRIPT.read_text()


def test_a_failed_update_unit_is_reported(box: Box) -> None:
    box.set_update_state("failed")

    box.run()

    assert box.metrics()["UpdateFailed"] == 1


def test_an_aws_failure_fails_the_run_so_the_unit_shows_it(box: Box) -> None:
    box.stub("aws", "exit 3")

    assert box.run().returncode != 0


@pytest.mark.parametrize(
    ("kind", "metric", "value"),
    [
        ("disk", "DiskUsedPercent", 100),
        ("data", "DataVolumeUsedPercent", 100),
        ("backup", "BackupAgeHours", 9999),
        ("update", "UpdateFailed", 1),
    ],
)
def test_fire_publishes_one_breaching_value_for_that_alert_only(box: Box, kind: str, metric: str, value: int) -> None:
    result = box.run("--fire", kind)

    assert result.returncode == 0, result.stderr
    assert box.metrics() == {metric: value}


def test_fire_data_publishes_even_while_the_volume_is_not_mounted(box: Box) -> None:
    box.set_data_volume(mounted=False)

    box.run("--fire", "data")

    assert box.metrics() == {"DataVolumeUsedPercent": 100}


def test_fire_refuses_an_unknown_alert(box: Box) -> None:
    result = box.run("--fire", "nonsense")

    assert result.returncode != 0
    assert not box.calls.exists()


def test_the_aws_cli_runs_from_a_pinned_image_that_can_reach_the_instance_role() -> None:
    text = SCRIPT.read_text()

    image = re.search(r"amazon/aws-cli:([\w.]+)", text)
    assert image
    assert re.fullmatch(r"\d+\.\d+\.\d+", image.group(1)), "pin an exact version, never latest"
    assert "--network host" in text, "host network: the monitor reads the role as the host, untouched by imds-guard.sh"
    assert '--user "$(id -u):$(id -g)"' in text
