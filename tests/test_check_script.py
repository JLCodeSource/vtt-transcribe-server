"""scripts/check.sh: one command runs every strict check in containers and names the steps that failed (bead vtt-e0x).

docker is a stub that logs each call ("<args>" per line in `calls`) and fails any call whose command contains a line of
the `fail` file, so no container runs. The real script is copied into a scratch repo, so its working directory is the
checkout it was given.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import RECORD_CALL, write_executable

SCRIPT = Path(__file__).parent.parent / "scripts" / "check.sh"
# step name -> a fragment of the command that runs it, as the stub docker sees it
STEPS = {
    "uv sync": "uv sync --frozen",
    "ruff format": "ruff format --check vtt_server tests scripts hatch_build.py",
    "ruff check": "ruff check .",
    "pytest": "pytest -q -p no:cacheprovider -W error",
    "npm ci": "npm ci",
    "svelte-check": "npm run check",
    "eslint": "npm run lint",
    "prettier": "npm run format:check",
    "vitest": "npm test",
}
STUB_DOCKER = (
    "#!/bin/sh\n"
    + RECORD_CALL
    + 'if [ -s "$FAKE_FAIL" ] && printf "%s\\n" "$*" | grep -qF -f "$FAKE_FAIL"; then echo "stub: failing" >&2; exit 1; fi\n'
)


class Checkout:
    """A scratch repo holding the script under test, with a stub docker first on PATH."""

    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.dir = root / "repo"
        (self.dir / "scripts").mkdir(parents=True)
        (self.dir / "frontend").mkdir()
        shutil.copy(SCRIPT, self.dir / "scripts" / "check.sh")
        self.stub = root / "stub"
        self.stub.mkdir()
        write_executable(self.stub / "docker", STUB_DOCKER)
        self.calls = root / "calls"
        self.fail = root / "fail"
        self.fail.write_text("")
        self.tmp = root / "tmp"
        self.tmp.mkdir()

    def run(self, *failing: str, group: str | None = None) -> subprocess.CompletedProcess[str]:
        self.fail.write_text("".join(f"{STEPS[name]}\n" for name in failing))
        env = {
            **os.environ,
            "PATH": f"{self.stub}{os.pathsep}{os.environ['PATH']}",
            "FAKE_LOG": str(self.calls),
            "FAKE_FAIL": str(self.fail),
            "TMPDIR": str(self.tmp),
        }
        return subprocess.run(
            [str(self.dir / "scripts" / "check.sh"), *([group] if group else [])],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    @property
    def docker_calls(self) -> list[str]:
        return self.calls.read_text().splitlines() if self.calls.exists() else []


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path)


def test_all_steps_pass_exits_zero_and_reports_each(checkout: Checkout) -> None:
    result = checkout.run()

    assert result.returncode == 0, result.stdout + result.stderr
    for name, fragment in STEPS.items():
        assert any(fragment in call for call in checkout.docker_calls), f"{name} never ran"
        assert f"PASS  {name}" in result.stdout


def test_a_failing_step_exits_non_zero_and_is_named(checkout: Checkout) -> None:
    result = checkout.run("ruff check")

    assert result.returncode != 0
    assert "FAIL  ruff check" in result.stdout
    assert "PASS  ruff format" in result.stdout
    assert "FAIL  ruff format" not in result.stdout


def test_a_failing_step_does_not_stop_the_later_steps(checkout: Checkout) -> None:
    result = checkout.run("ruff format", "svelte-check")

    assert result.returncode != 0
    assert "FAIL  ruff format" in result.stdout
    assert "FAIL  svelte-check" in result.stdout
    for later in ("ruff check", "pytest", "npm ci", "eslint", "prettier", "vitest"):
        assert f"PASS  {later}" in result.stdout, later


def test_steps_run_in_the_documented_images_as_the_calling_user(checkout: Checkout) -> None:
    checkout.run()

    python_calls = [c for c in checkout.docker_calls if "ghcr.io/astral-sh/uv:python3.12-bookworm-slim" in c]
    node_calls = [c for c in checkout.docker_calls if "node:22-slim" in c]
    assert len(python_calls) == 4
    assert len(node_calls) == 5
    for call in checkout.docker_calls:
        assert f"--user {os.getuid()}:{os.getgid()}" in call
        assert "HOME=/tmp/" in call
    for call in python_calls:
        assert "UV_CACHE_DIR=/tmp/" in call
        assert "UV_PROJECT_ENVIRONMENT=/tmp/" in call
