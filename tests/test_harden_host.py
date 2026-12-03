"""deploy/aws-test/harden-host.sh: the idempotent host hardening that deploy.sh runs on the box (as root).

The script is run here against fake `ufw`, `apt-get`, `systemctl`, `swapon`, `fallocate`, `mkswap` and `sshd` that record their
calls, with HARDEN_ETC and HARDEN_SWAPFILE pointing into a temp dir, so nothing on this machine is touched.
"""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, RECORD_CALL

SCRIPT = AWS_TEST_DIR / "harden-host.sh"


@dataclass
class Box:
    root: Path

    @property
    def etc(self) -> Path:
        return self.root / "etc"

    @property
    def swapfile(self) -> Path:
        return self.root / "swapfile"

    @property
    def calls(self) -> list[str]:
        log = self.root / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    @property
    def ufw_calls(self) -> list[str]:
        return [call for call in self.calls if call.startswith("ufw")]

    def forget_calls(self) -> None:
        (self.root / "calls.log").unlink(missing_ok=True)

    def run(self, *args: str, swapon: str = "", sshd_ok: bool = True) -> subprocess.CompletedProcess[str]:
        (self.root / "swapon.out").write_text(swapon)
        env = {
            "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "HARDEN_ETC": str(self.etc),
            "HARDEN_SWAPFILE": str(self.swapfile),
            "HARDEN_SBIN": str(self.root / "sbin"),
            "FAKE_LOG": str(self.root / "calls.log"),
            "FAKE_SWAPON": str(self.root / "swapon.out"),
            "FAKE_SSHD_STATUS": "0" if sshd_ok else "1",
        }
        return subprocess.run([str(SCRIPT), *args], capture_output=True, text=True, env=env, check=False)


@pytest.fixture
def box(tmp_path: Path) -> Box:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (tmp_path / "etc").mkdir()
    recorder = "#!/bin/sh\n" + RECORD_CALL
    for name in ("ufw", "apt-get", "systemctl", "mkswap", "iptables"):
        (bindir / name).write_text(recorder)
    (bindir / "fallocate").write_text(recorder + 'for last; do :; done; : > "$last"\n')
    (bindir / "swapon").write_text(recorder + 'case "$1" in --show*) cat "$FAKE_SWAPON" ;; esac\n')
    (bindir / "sshd").write_text(recorder + 'exit "$FAKE_SSHD_STATUS"\n')
    # mount-data-volume.sh sees no disk at all here (it then skips): no real disk is ever looked at
    (bindir / "lsblk").write_text("#!/bin/sh\n")
    (bindir / "blkid").write_text("#!/bin/sh\nexit 2\n")
    for tool in bindir.iterdir():
        tool.chmod(0o755)
    return Box(tmp_path)


def test_ufw_denies_incoming_rate_limits_ssh_from_anywhere_and_opens_the_web_ports(box: Box) -> None:
    """The security group is the only IP allow-list: ufw names no address, so a changed home IP cannot lock us out."""
    result = box.run()

    assert result.returncode == 0, result.stderr
    assert box.ufw_calls == [
        "ufw default deny incoming",
        "ufw default allow outgoing",
        "ufw limit 22/tcp",
        "ufw allow 80/tcp",
        "ufw allow 443/tcp",
        "ufw --force enable",
    ]


def test_it_installs_the_packages_and_enables_the_services(box: Box) -> None:
    box.run()

    install = next(call for call in box.calls if call.startswith("apt-get install"))
    for package in ("ufw", "unattended-upgrades", "fail2ban"):
        assert package in install
    assert "systemctl enable --now fail2ban" in box.calls
    assert "systemctl enable --now apt-daily-upgrade.timer" in box.calls


def test_it_installs_the_config_files(box: Box) -> None:
    box.run()

    assert (box.etc / "docker/daemon.json").read_text() == (AWS_TEST_DIR / "docker-daemon.json").read_text()
    assert (box.etc / "apt/apt.conf.d/20auto-upgrades").read_text() == (AWS_TEST_DIR / "20auto-upgrades").read_text()
    assert (box.etc / "fail2ban/jail.d/vtt-sshd.local").read_text() == (AWS_TEST_DIR / "fail2ban-sshd.local").read_text()


def test_it_makes_a_private_two_gigabyte_swap_file_and_keeps_it_across_reboots(box: Box) -> None:
    box.run()

    assert f"fallocate -l 2G {box.swapfile}" in box.calls
    assert f"swapon {box.swapfile}" in box.calls
    assert oct(box.swapfile.stat().st_mode & 0o777) == "0o600"
    assert (box.etc / "fstab").read_text().count(f"{box.swapfile} none swap sw 0 0") == 1


def test_it_leaves_an_active_swap_file_alone_and_does_not_duplicate_the_fstab_entry(box: Box) -> None:
    box.run()
    box.forget_calls()
    box.run(swapon=f"{box.swapfile}\n")

    assert not any(call.startswith(("fallocate", "mkswap", "swapon /")) for call in box.calls)
    assert (box.etc / "fstab").read_text().count("none swap") == 1


def test_docker_restarts_only_when_the_daemon_config_changed(box: Box) -> None:
    box.run()
    assert "systemctl restart docker" in box.calls
    box.forget_calls()

    box.run()

    assert "systemctl restart docker" not in box.calls


def test_it_installs_the_sshd_drop_in_and_validates_it_before_reloading_sshd(box: Box) -> None:
    result = box.run()

    assert result.returncode == 0, result.stderr
    drop_in = box.etc / "ssh/sshd_config.d/10-vtt-hardening.conf"
    assert drop_in.read_text() == (AWS_TEST_DIR / "sshd-hardening.conf").read_text()
    assert box.calls.index("sshd -t") < box.calls.index("systemctl reload ssh")


def test_it_removes_the_drop_in_and_stops_when_sshd_rejects_it(box: Box) -> None:
    """A drop-in that fails `sshd -t` must not stay installed: the next sshd restart or reboot would lock us out."""
    result = box.run(sshd_ok=False)

    assert result.returncode != 0
    assert not (box.etc / "ssh/sshd_config.d/10-vtt-hardening.conf").exists()
    assert "systemctl reload ssh" not in box.calls
    assert box.ufw_calls == []


def test_it_refreshes_the_package_lists_before_installing(box: Box) -> None:
    """The existing box's lists may be stale, so installing without an update can fail or pick old versions."""
    box.run()

    install = next(i for i, call in enumerate(box.calls) if call.startswith("apt-get install"))
    assert box.calls.index("apt-get update -q") < install


def test_it_installs_and_applies_the_imds_guard_and_keeps_it_across_reboots(box: Box) -> None:
    """Containers can reach the instance role (hop limit 2): only production's server may, from the first boot on."""
    result = box.run()

    assert result.returncode == 0, result.stderr
    assert (box.root / "sbin/vtt-imds-guard").read_text() == (AWS_TEST_DIR / "imds-guard.sh").read_text()
    unit = box.etc / "systemd/system/vtt-imds-guard.service"
    assert unit.read_text() == (AWS_TEST_DIR / "vtt-imds-guard.service").read_text()
    assert "systemctl enable vtt-imds-guard.service" in box.calls
    assert any(call.startswith("iptables -I DOCKER-USER") for call in box.calls)  # applied now, not only at boot


def test_it_mounts_the_postgresql_volume_when_it_is_attached(box: Box) -> None:
    result = box.run()

    assert result.returncode == 0, result.stderr
    assert "mount-data-volume.sh: data volume not attached yet" in result.stdout  # the stub box has no disk
