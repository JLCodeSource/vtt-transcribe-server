"""Tests for vtt-transcribe-server."""

import os
import re
import subprocess
from pathlib import Path

# The AWS edge box's deploy files, shared by the tests that read them
AWS_TEST_DIR = Path(__file__).parent.parent / "deploy" / "aws-test"
TOFU_DIR = AWS_TEST_DIR / "tofu"  # the OpenTofu config for the box
EDGE_COMPOSE = AWS_TEST_DIR / "compose.yml"
PROD_COMPOSE = AWS_TEST_DIR / "compose.prod.yml"  # production: pinned release, beside edge

# harden-host.sh and every file it installs: what deploy.sh ships and what OpenTofu's user_data embeds
HARDENING_FILES = (
    "harden-host.sh",
    "sshd-hardening.conf",
    "docker-daemon.json",
    "20auto-upgrades",
    "fail2ban-sshd.local",
    "mount-data-volume.sh",
    "imds-guard.sh",
    "vtt-imds-guard.service",
)

# 82 bytes: HS512 wants a key of at least 64 bytes (RFC 7518 section 3.2), or PyJWT warns
TEST_SECRET_KEY = "test-secret-key-for-jwt-signing-only-padded-to-at-least-sixty-four-bytes-for-hs512"


# The body line of a stub binary that records how it was called ("<name> <args>") in $FAKE_LOG, for host-script tests.
RECORD_CALL = 'echo "$(basename "$0") $*" >> "$FAKE_LOG"\n'


def write_executable(path: Path, text: str) -> None:
    """Write a script (or a stub binary) and make it executable: the pattern every shell-script test fixture repeats."""
    path.write_text(text)
    path.chmod(0o755)


def tofu_resource(text: str, rtype: str, name: str) -> str:
    """The body of `resource "rtype" "name" { ... }` in OpenTofu source (up to the closing brace at column 0)."""
    match = re.search(rf'^resource "{rtype}" "{name}" \{{\n(.*?)^\}}', text, flags=re.DOTALL | re.MULTILINE)
    assert match, f"resource {rtype}.{name} not found"
    return match.group(1)


def run_with_stub_bin(
    script: Path, args: tuple[str, ...], bin_dir: Path, log: Path, stdin: str = "", **env: str
) -> subprocess.CompletedProcess[str]:
    """Run a host script with `bin_dir` first on PATH (its stub docker/aws) and $LOG naming the file the stubs record to."""
    full_env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "LOG": str(log), **env}
    return subprocess.run([str(script), *args], input=stdin, capture_output=True, text=True, env=full_env, check=False)
