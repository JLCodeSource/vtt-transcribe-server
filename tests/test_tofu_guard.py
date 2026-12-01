"""Tests for the state guard in deploy/aws-test/tofu/tofu.sh.

The repo's tofu folder has no state (it is untracked and lives with the operator). Running plan/apply there would try to
create a second box, so tofu.sh must refuse unless the state is present or NEW_BOX=1 is set.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import TOFU_DIR

SCRIPT = TOFU_DIR / "tofu.sh"


@pytest.fixture
def tofu_dir(tmp_path: Path) -> Path:
    """A copy of tofu.sh next to a fake `docker` that records its arguments instead of running anything."""
    folder = tmp_path / "tofu"
    folder.mkdir()
    shutil.copy(SCRIPT, folder / "tofu.sh")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "docker"
    fake.write_text(f'#!/bin/sh\necho "$@" > "{tmp_path}/docker-args"\n')
    fake.chmod(0o755)
    return folder


def run(folder: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    path = f"{folder.parent / 'bin'}{os.pathsep}{os.environ['PATH']}"
    return subprocess.run(
        [str(folder / "tofu.sh"), *args],
        capture_output=True,
        text=True,
        env={"PATH": path, "HOME": str(folder.parent), **env},
        check=False,
    )


def docker_args(folder: Path) -> list[str]:
    """The arguments the fake docker received, or [] if tofu.sh never reached it."""
    recorded = folder.parent / "docker-args"
    return recorded.read_text().split() if recorded.exists() else []


@pytest.mark.parametrize("command", ["plan", "apply", "destroy"])
def test_refuses_state_changing_commands_without_state(tofu_dir: Path, command: str) -> None:
    result = run(tofu_dir, command)

    assert result.returncode != 0
    assert "vtt-prod-tofu-state" in result.stderr
    assert docker_args(tofu_dir) == []


def test_new_box_overrides_the_guard(tofu_dir: Path) -> None:
    result = run(tofu_dir, "plan", NEW_BOX="1")

    assert result.returncode == 0
    assert docker_args(tofu_dir)[-1] == "plan"


def test_runs_when_state_is_present(tofu_dir: Path) -> None:
    (tofu_dir / "terraform.tfstate").write_text("{}")

    assert run(tofu_dir, "apply").returncode == 0


def test_init_and_output_are_not_guarded(tofu_dir: Path) -> None:
    assert run(tofu_dir, "init").returncode == 0
    assert run(tofu_dir, "output").returncode == 0


def test_opentofu_image_is_pinned() -> None:
    assert "opentofu:latest" not in SCRIPT.read_text()


def write_backend_marker(folder: Path, backend_type: str) -> None:
    """What `tofu init` leaves in .terraform/terraform.tfstate once a backend is configured."""
    marker = folder / ".terraform" / "terraform.tfstate"
    marker.parent.mkdir()
    marker.write_text(f'{{"version": 3, "backend": {{"type": "{backend_type}", "config": {{}}}}}}')


@pytest.mark.parametrize("command", ["plan", "apply", "destroy"])
def test_runs_when_an_s3_backend_is_configured(tofu_dir: Path, command: str) -> None:
    write_backend_marker(tofu_dir, "s3")

    result = run(tofu_dir, command)

    assert result.returncode == 0
    assert docker_args(tofu_dir)[-1] == command


def test_a_local_backend_marker_is_not_remote_state(tofu_dir: Path) -> None:
    write_backend_marker(tofu_dir, "local")

    result = run(tofu_dir, "apply")

    assert result.returncode != 0
    assert docker_args(tofu_dir) == []


def test_an_empty_backend_marker_is_not_remote_state(tofu_dir: Path) -> None:
    (tofu_dir / ".terraform").mkdir()
    (tofu_dir / ".terraform" / "terraform.tfstate").write_text("")

    assert run(tofu_dir, "plan").returncode != 0


def test_passes_the_cloudflare_token_file_to_the_container_when_it_exists(tofu_dir: Path) -> None:
    """The token (CLOUDFLARE_API_TOKEN) lives in ~/.config/vtt/.env, outside the repo; it reaches tofu as an env file."""
    env_file = tofu_dir.parent / ".config" / "vtt" / ".env"
    env_file.parent.mkdir(parents=True)
    env_file.write_text("CLOUDFLARE_API_TOKEN=placeholder\n")

    assert run(tofu_dir, "init").returncode == 0

    args = docker_args(tofu_dir)
    assert args[args.index("--env-file") + 1] == str(env_file)


def test_runs_without_the_token_file_when_it_does_not_exist(tofu_dir: Path) -> None:
    assert run(tofu_dir, "init").returncode == 0

    assert "--env-file" not in docker_args(tofu_dir)


def test_mounts_the_deploy_folder_so_main_tf_can_read_the_hardening_files(tofu_dir: Path) -> None:
    """main.tf embeds ../harden-host.sh and friends with file(): the container must see tofu/'s parent folder."""
    (tofu_dir / "terraform.tfstate").write_text("{}")

    run(tofu_dir, "plan")

    args = docker_args(tofu_dir)
    assert f"{tofu_dir.parent}:/w" in args
    assert args[args.index("-w") + 1] == "/w/tofu"
