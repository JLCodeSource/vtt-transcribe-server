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
    """The maintenance switch reaches Caddy only by recreating it: compose does that when VTT_MAINTENANCE changes."""
    up = poller_up_line()

    assert "--no-recreate" not in up


def test_two_poller_runs_never_overlap(tmp_path: Path) -> None:
    """The timer and a deploy's run must not recreate containers at the same moment (seen live: a name conflict)."""
    stack = tmp_path / "stack"
    stack.mkdir()
    write_executable(stack / "update.sh", (AWS_TEST_DIR / "update.sh").read_text())
    write_executable(stack / "update-prod.sh", "#!/bin/sh\nexit 0\n")
    write_executable(stack / "prune-images.sh", "#!/bin/sh\nexit 0\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "log"
    write_executable(
        bindir / "docker",
        f'#!/bin/sh\ncase "$*" in *" up "*) echo "start $$" >> "{log}"; sleep 0.5; echo "end $$" >> "{log}";; esac\n',
    )
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}

    runs = [subprocess.Popen([str(stack / "update.sh")], env=env, stdout=subprocess.DEVNULL) for _ in range(2)]
    assert [run.wait(timeout=30) for run in runs] == [0, 0]

    events = [line.split()[0] for line in log.read_text().splitlines()]
    assert events == ["start", "end", "start", "end"]


def run_poller(tmp_path: Path, prod_exit: int = 0, prune_exit: int = 0) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """update.sh in a stack whose production updater and image clean-up are stubs that log what they saw."""
    stack = tmp_path / "stack"
    stack.mkdir()
    log = tmp_path / "log"
    log.write_text("")
    write_executable(stack / "update.sh", (AWS_TEST_DIR / "update.sh").read_text())
    write_executable(stack / "update-prod.sh", f'#!/bin/sh\necho prod >> "{log}"\nexit {prod_exit}\n')
    write_executable(
        stack / "prune-images.sh",
        f'#!/bin/sh\nflock -n .update.lock true && echo "prune unlocked" >> "{log}" || echo "prune locked" >> "{log}"\n'
        f"exit {prune_exit}\n",
    )
    bindir = tmp_path / "bin"
    bindir.mkdir()
    write_executable(bindir / "docker", "#!/bin/sh\nexit 0\n")
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}
    result = subprocess.run([str(stack / "update.sh")], capture_output=True, text=True, env=env, check=False)
    return result, log.read_text().splitlines()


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
