"""deploy/aws-test/mount-data-volume.sh: PostgreSQL's EBS volume is formatted once, found by label and mounted.

Run against fake `lsblk`, `blkid`, `mkfs.ext4`, `mount` and `mountpoint` that record their calls, with the mount point and
fstab in a temp dir, so no real disk is ever touched. The script must never format anything but the one blank,
unpartitioned, non-root disk.
"""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, write_executable

SCRIPT = AWS_TEST_DIR / "mount-data-volume.sh"
ROOT_DISK = 'NAME="nvme0n1" TYPE="disk" FSTYPE="" PKNAME=""\nNAME="nvme0n1p1" TYPE="part" FSTYPE="ext4" PKNAME="nvme0n1"\n'
BLANK = 'NAME="nvme1n1" TYPE="disk" FSTYPE="" PKNAME=""\n'


@dataclass
class Box:
    root: Path

    @property
    def mount(self) -> Path:
        return self.root / "srv" / "vtt-pgdata"

    @property
    def fstab(self) -> Path:
        return self.root / "etc" / "fstab"

    @property
    def calls(self) -> list[str]:
        log = self.root / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def run(self, devices: str, *, labelled: bool = False, mounts: bool = True) -> subprocess.CompletedProcess[str]:
        (self.root / "lsblk.out").write_text(devices)
        env = {
            "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "DATA_MOUNT": str(self.mount),
            "HARDEN_ETC": str(self.root / "etc"),
            "FAKE_LOG": str(self.root / "calls.log"),
            "FAKE_DIR": str(self.root),
            "FAKE_LABELLED": "1" if labelled else "",
            "FAKE_MOUNTS": "1" if mounts else "",
        }
        return subprocess.run([str(SCRIPT)], capture_output=True, text=True, env=env, check=False)


@pytest.fixture
def box(tmp_path: Path) -> Box:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (tmp_path / "etc").mkdir()
    log = 'echo "$(basename "$0") $*" >> "$FAKE_LOG"\n'
    write_executable(bindir / "lsblk", '#!/bin/sh\ncat "$FAKE_DIR/lsblk.out"\n')
    # blkid -L <label>: found once formatted (or when the test says so); blkid -p <dev>: a blank disk has no signature
    write_executable(
        bindir / "blkid",
        '#!/bin/sh\ncase "$1" in\n  -L) [ -n "$FAKE_LABELLED" ] || [ -f "$FAKE_DIR/formatted" ] ;;\n  -p) exit 2 ;;\nesac\n',
    )
    write_executable(bindir / "mkfs.ext4", f'#!/bin/sh\n{log}: > "$FAKE_DIR/formatted"\n')
    write_executable(bindir / "mount", f'#!/bin/sh\n{log}[ -n "$FAKE_MOUNTS" ] && : > "$FAKE_DIR/mounted"\n')
    write_executable(bindir / "mountpoint", '#!/bin/sh\n[ -f "$FAKE_DIR/mounted" ]\n')
    return Box(tmp_path)


def test_the_one_blank_disk_is_formatted_labelled_and_mounted(box: Box) -> None:
    result = box.run(ROOT_DISK + BLANK)

    assert result.returncode == 0, result.stderr
    assert "mkfs.ext4 -q -L vtt-pgdata /dev/nvme1n1" in box.calls
    assert f"mount {box.mount}" in box.calls
    assert f"LABEL=vtt-pgdata {box.mount} ext4 defaults,nofail,noatime 0 2" in box.fstab.read_text().splitlines()
    assert (box.mount / "pgdata").is_dir()
    assert oct((box.mount / "pgdata").stat().st_mode & 0o777) == "0o700"


def test_a_labelled_volume_is_never_formatted_again_and_a_rerun_changes_nothing(box: Box) -> None:
    for _ in range(2):
        assert box.run(ROOT_DISK + BLANK, labelled=True).returncode == 0

    assert not [call for call in box.calls if call.startswith("mkfs")]
    assert box.fstab.read_text().count("LABEL=vtt-pgdata") == 1


def test_no_volume_attached_yet_is_skipped_without_touching_anything(box: Box) -> None:
    """A new box boots before OpenTofu attaches the volume: user_data skips, deploy.sh does it later."""
    result = box.run(ROOT_DISK)

    assert result.returncode == 0
    assert "not attached" in result.stdout
    assert box.calls == []
    assert not box.fstab.exists()


def test_two_blank_disks_are_refused_rather_than_guessed(box: Box) -> None:
    result = box.run(ROOT_DISK + BLANK + BLANK.replace("nvme1n1", "nvme2n1"))

    assert result.returncode == 1
    assert "more than one" in result.stderr
    assert box.calls == []


def test_a_disk_with_a_filesystem_or_partitions_is_never_a_candidate(box: Box) -> None:
    used = 'NAME="nvme1n1" TYPE="disk" FSTYPE="xfs" PKNAME=""\n'
    result = box.run(ROOT_DISK + used)

    assert result.returncode == 0
    assert box.calls == []


def test_postgresql_s_folder_is_never_made_on_the_root_disk_when_the_mount_fails(box: Box) -> None:
    result = box.run(ROOT_DISK + BLANK, mounts=False)

    assert result.returncode == 1
    assert "not mounted" in result.stderr
    assert not (box.mount / "pgdata").exists()
