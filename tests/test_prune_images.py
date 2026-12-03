"""prune-images.sh: after each update the box removes the Docker images nothing uses (bead vtt-edge-image-cleanup).

docker is a stub over two text files: `images` ("<id> <repository>:<tag>" per image, as `docker image ls` lists them)
and `containers` ("<container id> <image id>", running or stopped). `docker image rm` logs its argument and drops the
image from `images`, so a test reads what is left on the "box". The real compose files and scripts are copied in, so the
pinned images come from them, as on the box.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, write_executable

SCRIPT = AWS_TEST_DIR / "prune-images.sh"
RELEASE = "ghcr.io/jlcodesource/vtt-transcribe-server"
STUB_DOCKER = """#!/bin/sh
case "$1 $2" in
  "ps -aq") cut -d' ' -f1 "$STUB/containers" ;;
  "inspect --format") shift 3; for c; do awk -v c="$c" '$1 == c { print $2 }' "$STUB/containers"; done ;;
  "image ls") cat "$STUB/images" ;;
  "image rm")
    echo "$3" >> "$STUB/removed"
    awk -v r="$3" '$1 != r && $2 != r' "$STUB/images" > "$STUB/images.next"
    mv "$STUB/images.next" "$STUB/images" ;;
  *) echo "stub docker: unexpected: $*" >&2; exit 1 ;;
esac
"""
# What the compose files and scripts pin: the timers' AWS CLI and alpine, edge's Mailpit and Caddy, production's database.
PINNED = ("amazon/aws-cli:2.22.35", "alpine:3.20.3", "axllent/mailpit:v1.21", "caddy:2.8.4-alpine", "postgres:16.9-alpine")


class Box:
    """A stack directory with the real deploy files, the script under test and a stub docker."""

    def __init__(self, root: Path) -> None:
        self.dir = root / "stack"
        shutil.copytree(AWS_TEST_DIR, self.dir, ignore=shutil.ignore_patterns("tofu"))
        self.stub = root / "stub"
        self.stub.mkdir()
        write_executable(self.stub / "docker", STUB_DOCKER)
        (self.stub / "containers").write_text("")
        (self.stub / "removed").write_text("")
        self.images: dict[str, str] = {}

    def image(self, ref: str, image_id: str | None = None) -> str:
        image_id = image_id or f"sha256:{len(self.images):064x}"
        self.images[ref if ref != "<none>:<none>" else f"{ref}#{image_id}"] = image_id
        return image_id

    def container(self, image_id: str) -> None:
        with (self.stub / "containers").open("a") as f:
            f.write(f"c{image_id[-6:]} {image_id}\n")

    def run(self) -> subprocess.CompletedProcess[str]:
        lines = [f"{image_id} {ref.split('#')[0]}" for ref, image_id in self.images.items()]
        (self.stub / "images").write_text("".join(f"{line}\n" for line in lines))
        env = {**os.environ, "PATH": f"{self.stub}{os.pathsep}{os.environ['PATH']}", "STUB": str(self.stub)}
        return subprocess.run([str(self.dir / "prune-images.sh")], capture_output=True, text=True, env=env, check=False)

    @property
    def left(self) -> set[str]:
        return {line.split()[1] for line in (self.stub / "images").read_text().splitlines()}

    @property
    def removed(self) -> list[str]:
        return (self.stub / "removed").read_text().splitlines()


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_images_nothing_uses_are_removed(box: Box) -> None:
    box.image("ghcr.io/jlcodesource/vtt-transcribe-web:old")
    box.image("vtt-transcribe-server-build:latest")
    dangling = box.image("<none>:<none>")

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert box.left == set()
    assert dangling in box.removed


def test_every_image_a_container_uses_is_kept_running_or_stopped(box: Box) -> None:
    edge = box.image(f"{RELEASE}:edge-local")
    held = box.image("<none>:<none>")  # an edge pinned by digest shows no tag
    stopped = box.image("some/tool:1.0")
    for image_id in (edge, held, stopped):
        box.container(image_id)

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert box.removed == []


def test_the_pinned_images_the_timers_and_stacks_run_are_kept_with_no_container(box: Box) -> None:
    for ref in PINNED:
        box.image(ref)

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert box.left == set(PINNED)


def test_the_pins_are_read_from_the_scripts_not_a_second_list(box: Box) -> None:
    """Bump the alpine pin in migrate-prod-storage.sh: the new alpine is the one kept, the old one goes."""
    migrate = box.dir / "migrate-prod-storage.sh"
    migrate.write_text(migrate.read_text().replace("ALPINE_IMAGE=alpine:3.20.3", "ALPINE_IMAGE=alpine:3.21.0"))
    box.image("alpine:3.20.3")
    box.image("alpine:3.21.0")

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert box.left == {"alpine:3.21.0"}


def test_the_previous_production_release_is_kept_for_rollback(box: Box) -> None:
    (box.dir / ".release.env").write_text("VTT_SERVER_TAG=0.3.0-local\n")
    box.container(box.image(f"{RELEASE}:0.3.0-local"))
    box.image(f"{RELEASE}:0.2.10-local")
    box.image(f"{RELEASE}:0.2.9-local")
    box.image(f"{RELEASE}:0.1.0-local")

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert box.left == {f"{RELEASE}:0.3.0-local", f"{RELEASE}:0.2.10-local"}


def test_after_a_rollback_the_applied_release_is_kept_even_if_production_is_down(box: Box) -> None:
    (box.dir / ".release.env").write_text("VTT_SERVER_TAG=0.1.0-local\n")
    for tag in ("0.1.0", "0.2.0", "0.3.0"):
        box.image(f"{RELEASE}:{tag}-local")

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert f"{RELEASE}:0.1.0-local" in box.left


def test_deploy_ships_the_clean_up_and_makes_it_executable() -> None:
    deploy = (AWS_TEST_DIR / "deploy.sh").read_text()
    stack_files = re.search(r'^STACK_FILES="([^"]*)"', deploy, flags=re.MULTILINE)

    assert stack_files
    assert "prune-images.sh" in stack_files[1].split()
    assert re.search(r"chmod \+x .*prune-images\.sh", deploy)
