"""update-prod.sh: the box applies the release tag pinned in the repo, safely, with no manual step.

docker is replaced by a stub that records its arguments, and curl by one that serves the "remote" tag file from a
file:// URL, so the tests need neither Docker nor a network (and not a curl binary, which the test image lacks).
"""

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from tests import AWS_TEST_DIR, write_executable

SCRIPT = AWS_TEST_DIR / "update-prod.sh"
STUB_DOCKER = """#!/bin/sh
echo "$*" >> "$LOG"
case "$*" in
  "network inspect"*) [ -z "${STUB_NO_NET:-}" ]; exit $? ;;
  "volume inspect"*) [ -z "${STUB_FRESH:-}" ]; exit $? ;;
  *" pull "*) [ -z "${STUB_PULL_FAIL:-}" ]; exit $? ;;
  *"ps -q"*) echo abc ;;
  *"inspect --format"*) echo "image-in-use sha256:0" ;;
esac
exit 0
"""
STUB_CURL = """#!/bin/sh
for last; do :; done
case "$last" in file://*) cat "${last#file://}" ;; *) exit 22 ;; esac
"""
ENV = (
    "PROD_SECRET_KEY=a\nPROD_SESSION_SECRET=b\nPROD_ENCRYPTION_KEY=c\nPROD_POSTGRES_PASSWORD=d\n"
    "PROD_SMTP_HOST=smtp.example.test\nPROD_SMTP_FROM=noreply@example.test\n"
    "PROD_MEDIA_BUCKET=vtt-media-example\n"  # written by migrate-prod-storage.sh once the data has moved
)


class Box:
    """A throwaway stack directory with the script, a stub docker and a 'remote' tag file."""

    def __init__(self, root: Path) -> None:
        self.dir = root / "stack"
        self.dir.mkdir()
        write_executable(self.dir / "update-prod.sh", SCRIPT.read_text())
        (self.dir / "box-lib.sh").write_text((AWS_TEST_DIR / "box-lib.sh").read_text())
        (self.dir / ".env").write_text(ENV)
        (self.dir / "prod-release.env").write_text("VTT_SERVER_TAG=0.1.0-local\n")  # what deploy.sh ships
        self.bin = root / "bin"
        self.bin.mkdir()
        write_executable(self.bin / "docker", STUB_DOCKER)
        write_executable(self.bin / "curl", STUB_CURL)
        self.log = root / "docker.log"
        self.log.write_text("")
        self.remote = root / "remote.env"

    def run(self, remote: str | None = "VTT_SERVER_TAG=0.2.2-local\n", **env: str) -> subprocess.CompletedProcess[str]:
        return self._run([], remote, **env)

    def run_with(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return self._run(list(args), "VTT_SERVER_TAG=0.2.2-local\n", **env)

    def _run(self, args: list[str], remote: str | None, **env: str) -> subprocess.CompletedProcess[str]:
        if remote is not None:
            self.remote.write_text(remote)
        url = f"file://{self.remote}" if remote is not None else "file:///nonexistent/prod-release.env"
        full_env = {
            **os.environ,
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "LOG": str(self.log),
            "VTT_RELEASE_URL": url,
            **env,
        }
        return subprocess.run(
            [str(self.dir / "update-prod.sh"), *args], capture_output=True, text=True, env=full_env, check=False
        )

    def apply_tag(self, tag: str) -> None:
        """Leave the box as an earlier run did: this release tag recorded as applied."""
        (self.dir / ".release.env").write_text(f"VTT_SERVER_TAG={tag}\n")

    @property
    def docker_calls(self) -> list[str]:
        return self.log.read_text().splitlines()

    @property
    def applied(self) -> str | None:
        path = self.dir / ".release.env"
        return path.read_text().strip() if path.exists() else None


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def test_a_new_tag_in_the_repo_is_pulled_recorded_and_brought_up(box: Box) -> None:
    result = box.run("# comment\nVTT_SERVER_TAG=0.2.2-local\n")

    assert result.returncode == 0, result.stderr
    assert box.applied == "VTT_SERVER_TAG=0.2.2-local"
    pulls = [c for c in box.docker_calls if " pull " in c]
    ups = [c for c in box.docker_calls if " up " in c]
    assert len(pulls) == len(ups) == 1
    assert "-f compose.prod.yml" in ups[0]
    assert "--env-file .env --env-file .release.env" in ups[0]
    assert ups[0].endswith("db server")


@pytest.mark.parametrize(
    "bad",
    [
        "edge",
        "latest",
        "0.2.2",
        "0.2.2-local\nVTT_SERVER_TAG=edge-local",
        "0.2.2-local; reboot",
        "../x-local",
        "$(id)-local",
        "",
    ],
)
def test_anything_that_is_not_a_plain_release_tag_is_refused_and_nothing_changes(box: Box, bad: str) -> None:
    box.apply_tag("0.2.1-local")

    result = box.run(f"VTT_SERVER_TAG={bad}\n")

    assert result.returncode != 0
    assert box.applied == "VTT_SERVER_TAG=0.2.1-local"
    assert box.docker_calls == []


def test_when_the_repo_cannot_be_fetched_the_last_applied_tag_keeps_running(box: Box) -> None:
    box.apply_tag("0.2.1-local")

    result = box.run(remote=None)

    assert result.returncode == 0, result.stderr
    assert box.applied == "VTT_SERVER_TAG=0.2.1-local"
    assert any(" up " in c for c in box.docker_calls)


def test_on_a_first_run_without_network_the_tag_deploy_shipped_is_used(box: Box) -> None:
    result = box.run(remote=None)

    assert result.returncode == 0, result.stderr
    assert box.applied == "VTT_SERVER_TAG=0.1.0-local"


def test_a_failed_pull_leaves_the_applied_tag_and_the_running_stack_alone(box: Box) -> None:
    box.apply_tag("0.2.1-local")

    result = box.run(STUB_PULL_FAIL="1")

    assert result.returncode != 0
    assert box.applied == "VTT_SERVER_TAG=0.2.1-local"
    assert not any(" up " in c for c in box.docker_calls)


@pytest.mark.parametrize("key", ["PROD_SMTP_HOST", "PROD_SMTP_FROM", "PROD_SECRET_KEY", "PROD_POSTGRES_PASSWORD"])
def test_production_waits_until_the_operator_has_filled_in_the_env(box: Box, key: str) -> None:
    (box.dir / ".env").write_text(re.sub(rf"^{key}=.*$", f"{key}=", ENV, flags=re.MULTILINE))

    result = box.run()

    assert result.returncode == 0
    assert key in result.stdout
    assert box.docker_calls == []


def test_production_is_held_back_until_its_storage_has_been_migrated(box: Box) -> None:
    """The new compose file binds the data volume and stores media in S3: running it before the migration has moved the
    data would start production empty. migrate-prod-storage.sh writes PROD_MEDIA_BUCKET last, when everything is moved."""
    (box.dir / ".env").write_text(ENV.replace("PROD_MEDIA_BUCKET=vtt-media-example\n", ""))

    result = box.run()

    assert result.returncode == 0
    assert "SKIP production: storage not migrated yet" in result.stdout
    assert "migrate-prod-storage.sh" in result.stdout
    assert box.docker_calls == []


def test_it_refuses_to_start_without_the_prod_network_that_the_edge_stack_creates(box: Box) -> None:
    result = box.run(STUB_NO_NET="1")

    assert result.returncode != 0
    assert "vtt-edge_prod" in result.stderr + result.stdout
    assert not any(" up " in c for c in box.docker_calls)


def test_fresh_volumes_are_handed_to_the_servers_user_with_the_pinned_image_only(box: Box) -> None:
    box.run(STUB_FRESH="1")

    chown = next(c for c in box.docker_calls if c.startswith("run "))
    assert "ghcr.io/jlcodesource/vtt-transcribe-server:0.2.2-local" in chown
    assert "--entrypoint chown" in chown
    assert "-R 1000:1000" in chown
    assert "alpine" not in chown


def test_existing_volumes_are_not_chowned_again(box: Box) -> None:
    box.run()

    assert not any(c.startswith("run ") for c in box.docker_calls)


def test_the_shipped_pin_is_a_local_release_tag_and_the_only_place_it_is_written() -> None:
    """Upgrade = change this one line, rollback = revert it: no other file may carry a tag."""
    shipped = (AWS_TEST_DIR / "prod-release.env").read_text()
    tag = re.search(r"^VTT_SERVER_TAG=(\d+\.\d+\.\d+-local)$", shipped, flags=re.MULTILINE)

    assert tag, shipped
    for path in AWS_TEST_DIR.rglob("*"):
        if path.is_file() and path.name != "prod-release.env" and ".terraform" not in path.parts:
            assert tag[1] not in path.read_text(errors="ignore"), path


def test_the_poller_runs_the_production_update_after_edge_and_fails_if_it_fails() -> None:
    update = (AWS_TEST_DIR / "update.sh").read_text()

    assert "./update-prod.sh" in update
    assert update.index("./update-prod.sh") > update.index("up -d")
    assert stat.S_IMODE(SCRIPT.stat().st_mode) & 0o100


def test_deploy_ships_the_production_files_and_makes_the_updater_executable() -> None:
    """deploy.sh copies STACK_FILES to the box: production's compose, updater and shipped pin must be among them."""
    deploy = (AWS_TEST_DIR / "deploy.sh").read_text()
    stack_files = re.search(r'^STACK_FILES="([^"]*)"', deploy, flags=re.MULTILINE)

    assert stack_files
    for name in ("compose.prod.yml", "update-prod.sh", "prod-release.env"):
        assert name in stack_files[1].split(), name
    assert re.search(r"chmod \+x .*update-prod\.sh", deploy)


def test_empty_oauth_settings_never_stop_production_starting(box: Box) -> None:
    """Characterisation: sign-in with Google or GitHub is optional, so only SMTP, the secrets and storage are required."""
    (box.dir / ".env").write_text(
        ENV + "PROD_GOOGLE_CLIENT_ID=\nPROD_GOOGLE_CLIENT_SECRET=\nPROD_GITHUB_CLIENT_ID=\nPROD_GITHUB_CLIENT_SECRET=\n"
    )

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert "SKIP" not in result.stdout
    assert any(" up " in c for c in box.docker_calls)


@pytest.mark.parametrize("missing", ["PROD_MEDIA_AWS_ACCESS_KEY_ID", "PROD_MEDIA_AWS_SECRET_ACCESS_KEY"])
def test_a_box_that_signs_in_with_keys_does_not_start_production_without_them(box: Box, missing: str) -> None:
    """Without its key the server would start, take uploads and fail to store every one of them."""
    keys = {"PROD_MEDIA_AWS_ACCESS_KEY_ID": "AKID", "PROD_MEDIA_AWS_SECRET_ACCESS_KEY": "secret", missing: ""}
    lines = "".join(f"{key}={value}\n" for key, value in keys.items())
    (box.dir / ".env").write_text(f"{ENV}VTT_AWS_AUTH=keys\n{lines}")

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert "SKIP production" in result.stdout
    assert missing in result.stdout
    assert box.docker_calls == []


def test_a_box_with_its_media_key_starts_production(box: Box) -> None:
    keys = "VTT_AWS_AUTH=keys\nPROD_MEDIA_AWS_ACCESS_KEY_ID=AKID\nPROD_MEDIA_AWS_SECRET_ACCESS_KEY=secret\n"
    (box.dir / ".env").write_text(ENV + keys)

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert any(" up " in call for call in box.docker_calls)


def test_a_standby_box_never_starts_production(box: Box) -> None:
    """Its database is empty or stale, and the server's orphan sweep deletes the media of every job it does not know."""
    (box.dir / ".env").write_text(ENV + "VTT_STANDBY=on\n")

    result = box.run()

    assert result.returncode == 0, result.stderr
    assert "SKIP production" in result.stdout
    assert "standby" in result.stdout
    assert box.docker_calls == []


def test_prepare_readies_a_standby_box_for_a_recovery_and_starts_nothing(box: Box) -> None:
    """recover-prod.sh needs an applied release and volumes the server can write: --prepare makes both, and no more."""
    (box.dir / ".env").write_text(ENV + "VTT_STANDBY=on\n")

    result = box.run_with("--prepare", STUB_FRESH="1")

    assert result.returncode == 0, result.stderr
    assert box.applied == "VTT_SERVER_TAG=0.2.2-local"
    assert any("chown" in call for call in box.docker_calls)
    assert not any(" up " in call for call in box.docker_calls)


def test_prepare_still_needs_the_operators_settings(box: Box) -> None:
    (box.dir / ".env").write_text("VTT_STANDBY=on\n")

    result = box.run_with("--prepare")

    assert result.returncode != 0
    assert "PROD_ENCRYPTION_KEY" in result.stdout + result.stderr
    assert box.docker_calls == []


def test_an_unknown_argument_is_refused(box: Box) -> None:
    result = box.run_with("--start")

    assert result.returncode != 0
    assert box.docker_calls == []
