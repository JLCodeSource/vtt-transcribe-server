"""update.sh keeps the HTTPS front running next to the server."""

import os
import subprocess
from pathlib import Path

from tests import AWS_TEST_DIR, write_executable


def poller_up_line() -> str:
    """The `docker compose ... up -d` line of update.sh: what the poller (re)creates every 5 minutes."""
    return next(line for line in (AWS_TEST_DIR / "update.sh").read_text().splitlines() if " up -d" in line)


def test_the_poller_brings_up_caddy_with_the_server() -> None:
    """Caddy is pinned and never pulled by the poller, but a fresh deploy (or a crashed stack) must start it."""
    up = poller_up_line()

    assert "server" in up
    assert "caddy" in up


def test_the_poller_lets_compose_recreate_caddy_when_its_environment_changes() -> None:
    """The maintenance switches reach Caddy only by recreating it: compose does that when one of them changes."""
    up = poller_up_line()

    assert "--no-recreate" not in up


class Poller:
    """update.sh in a throwaway stack: production's updater, the image clean-up and docker are stubs that write to log."""

    def __init__(self, root: Path, prod: str = "", prune: str = "", docker: str = "") -> None:
        self.stack = root / "stack"
        self.stack.mkdir()
        self.log = root / "log"
        self.log.write_text("")
        write_executable(self.stack / "update.sh", (AWS_TEST_DIR / "update.sh").read_text())
        (self.stack / "box-lib.sh").write_text((AWS_TEST_DIR / "box-lib.sh").read_text())
        write_executable(self.stack / "update-prod.sh", f"#!/bin/sh\n{prod}\n")
        write_executable(self.stack / "prune-images.sh", f"#!/bin/sh\n{prune}\n")
        bindir = root / "bin"
        bindir.mkdir()
        write_executable(bindir / "docker", f"#!/bin/sh\n{docker}\n")
        self.env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}

    def run(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(self.stack / "update.sh")], capture_output=True, text=True, env=self.env, check=False)

    @property
    def logged(self) -> list[str]:
        return self.log.read_text().splitlines()


def test_two_poller_runs_never_overlap(tmp_path: Path) -> None:
    """The timer and a deploy's run must not recreate containers at the same moment (seen live: a name conflict)."""
    log = tmp_path / "log"
    poller = Poller(
        tmp_path, docker=f'case "$*" in *" up "*) echo "start $$" >> "{log}"; sleep 0.5; echo "end $$" >> "{log}";; esac'
    )

    runs = [subprocess.Popen([str(poller.stack / "update.sh")], env=poller.env, stdout=subprocess.DEVNULL) for _ in range(2)]
    assert [run.wait(timeout=30) for run in runs] == [0, 0]

    assert [line.split()[0] for line in poller.logged] == ["start", "end", "start", "end"]


def run_poller(tmp_path: Path, prod_exit: int = 0, prune_exit: int = 0) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run update.sh once; production and the clean-up log their turn, the clean-up also whether the lock is held."""
    log = tmp_path / "log"
    poller = Poller(
        tmp_path,
        prod=f'echo prod >> "{log}"; exit {prod_exit}',
        prune=f'if flock -n .update.lock true; then echo unlocked; else echo "prune locked"; fi >> "{log}"; exit {prune_exit}',
    )
    result = poller.run()
    return result, poller.logged


def test_unused_images_are_removed_after_both_updates_while_the_lock_is_held(tmp_path: Path) -> None:
    """Never prune mid-update: the clean-up runs last, inside update.sh's lock."""
    result, log = run_poller(tmp_path)

    assert result.returncode == 0, result.stderr
    assert log == ["prod", "prune locked"]


def test_a_failed_production_update_still_cleans_up_and_still_fails_the_run(tmp_path: Path) -> None:
    result, log = run_poller(tmp_path, prod_exit=3)

    assert result.returncode == 3
    assert log == ["prod", "prune locked"]


def test_a_failed_clean_up_is_a_warning_not_a_failed_update(tmp_path: Path) -> None:
    """A failed update raises the UpdateFailed alarm; an image that could not be removed should not."""
    result, _ = run_poller(tmp_path, prune_exit=1)

    assert result.returncode == 0
    assert "image clean-up failed" in result.stderr


def test_the_poller_no_longer_prunes_only_dangling_images() -> None:
    """prune-images.sh removes dangling images too, and only after production is updated."""
    assert "docker image prune" not in (AWS_TEST_DIR / "update.sh").read_text()


def test_a_standby_box_does_not_start_caddy(tmp_path: Path) -> None:
    """DNS still names the other box, so every certificate order would fail and use up Let's Encrypt's retry limits."""
    log = tmp_path / "log"
    poller = Poller(tmp_path, docker=f'echo "$*" >> "{log}"')
    (poller.stack / ".env").write_text("VTT_STANDBY=on\n")

    result = poller.run()

    assert result.returncode == 0, result.stderr
    (up,) = [line for line in poller.logged if " up " in line]
    assert up.split()[-1] == "server"
