"""update.sh keeps the HTTPS front running next to the server."""

import os
import shutil
import subprocess
from pathlib import Path

from tests import AWS_TEST_DIR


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
    shutil.copy(AWS_TEST_DIR / "update.sh", stack / "update.sh")
    (stack / "update-prod.sh").write_text("#!/bin/sh\nexit 0\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "log"
    (bindir / "docker").write_text(
        "#!/bin/sh\n"
        'case "$*" in *" up "*) echo "start $$" >> "' + str(log) + '"; sleep 0.5; echo "end $$" >> "' + str(log) + '";; esac\n'
    )
    for script in (stack / "update.sh", stack / "update-prod.sh", bindir / "docker"):
        script.chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}

    runs = [subprocess.Popen([str(stack / "update.sh")], env=env, stdout=subprocess.DEVNULL) for _ in range(2)]
    assert [run.wait(timeout=30) for run in runs] == [0, 0]

    events = [line.split()[0] for line in log.read_text().splitlines()]
    assert events == ["start", "end", "start", "end"]
