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


def recorded_calls(log: Path, command: str) -> list[str]:
    """The lines a stub binary recorded in `log` that start with `command` (none when nothing was called)."""
    return [line for line in log.read_text().splitlines() if line.startswith(command)] if log.exists() else []


def write_executable(path: Path, text: str) -> None:
    """Write a script (or a stub binary) and make it executable: the pattern every shell-script test fixture repeats."""
    path.write_text(text)
    path.chmod(0o755)


def _tofu_block(text: str, header: str) -> str:
    """The body of the top-level block `header { ... }` in OpenTofu source (up to the closing brace at column 0)."""
    match = re.search(rf"^{re.escape(header)} \{{\n(.*?)^\}}", text, flags=re.DOTALL | re.MULTILINE)
    assert match, f"{header} not found"
    return match.group(1)


def tofu_resource(text: str, rtype: str, name: str) -> str:
    """The body of `resource "rtype" "name" { ... }`."""
    return _tofu_block(text, f'resource "{rtype}" "{name}"')


def tofu_module_call(text: str, name: str) -> str:
    """The body of `module "name" { ... }`."""
    return _tofu_block(text, f'module "{name}"')


def tofu_variable(text: str, name: str) -> str:
    """The body of `variable "name" { ... }`."""
    return _tofu_block(text, f'variable "{name}"')


def tofu_actions(policy: str) -> set[str]:
    """Every IAM action the `Action = [...]` lists of a policy block grant."""
    lists = re.findall(r"Action\s*=\s*\[(.*?)\]", policy)
    return {action for actions in lists for action in re.findall(r'"([^"]+)"', actions)}


def run_with_stub_bin(
    script: Path, args: tuple[str, ...], bin_dir: Path, log: Path, stdin: str = "", **env: str
) -> subprocess.CompletedProcess[str]:
    """Run a host script with `bin_dir` first on PATH (its stub docker/aws) and $LOG naming the file the stubs record to."""
    full_env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "LOG": str(log), **env}
    return subprocess.run([str(script), *args], input=stdin, capture_output=True, text=True, env=full_env, check=False)


BACKUP_ACCOUNT = "111111111111"
_BACKUP_STUB = r"""#!/bin/sh
echo "$*" >> "$LOG"
sdir=""
for a; do case $a in *:/s) sdir=${a%:/s} ;; esac; done
tables() { printf '%s' "${1:-api_keys|0\ntranscription_jobs|2\nusers|3\n}"; }
case "$*" in
  *"sts get-caller-identity"*) echo @@ACCOUNT@@ ;;
  *"s3 ls"*)
    echo "2026-12-01 03:31:00 5 prod/20261201T030000Z/SHA256SUMS"
    echo "2026-12-02 03:31:00 5 prod/20261202T030000Z/SHA256SUMS"
    echo "2026-12-02 03:30:00 5 prod/20261202T030000Z/db.dump"
    echo "2026-12-03 03:30:00 5 prod/20261203T030000Z/db.dump" ;;
  *"s3 cp"*)
    for last; do :; done
    case ${last##*/} in
      db.dump) echo PGDMP > "$sdir/db.dump"; [ -z "${STUB_CORRUPT:-}" ] || echo tampered >> "$sdir/db.dump" ;;
      tables.txt) tables "${STUB_TABLES:-}" | sed 's/\\n/\n/g' > "$sdir/tables.txt" ;;
      files.tar.gz) echo old-archive > "$sdir/files.tar.gz" ;;
      SHA256SUMS)
        (cd "$sdir"
         echo PGDMP > db.dump; tables "${STUB_TABLES:-}" | sed 's/\\n/\n/g' > tables.txt
         if [ -n "${STUB_OLD_FORMAT:-}" ]; then echo old-archive > files.tar.gz; sha256sum db.dump files.tar.gz tables.txt
         else sha256sum db.dump tables.txt; fi > SHA256SUMS
         rm -f db.dump tables.txt files.tar.gz) ;;
    esac ;;
  *pg_restore*) [ -z "${STUB_RESTORE_FAIL:-}" ] || exit 1 ;;
  *psql*) tables "${STUB_RESTORED:-${STUB_TABLES:-}}" | sed 's/\\n/\n/g' ;;
@@EXTRA@@esac
exit 0
"""


def stub_backup_docker(extra_arms: str = "") -> str:
    """A stub `docker` for the backup-restoring scripts: it records its arguments in $LOG and plays the AWS CLI (a bucket of
    fake backups, 20261203T030000Z unfinished), pg_restore and psql. `extra_arms` adds `case` arms (before esac)."""
    return _BACKUP_STUB.replace("@@ACCOUNT@@", BACKUP_ACCOUNT).replace("@@EXTRA@@", extra_arms)


def s3_downloads(calls: list[str]) -> list[str]:
    """The s3:// URLs the recorded stub-docker calls copied from, in order."""
    return [m.group(0) for c in calls if "s3 cp" in c if (m := re.search(r"s3://\S+", c))]


def install_backup_stack_files(stack: Path, script: Path, docker_stub: str) -> tuple[Path, Path]:
    """Lay out a throwaway stack directory for a backup-restoring script: the script, its sourced libraries and SQL,
    plus a `bin` beside it holding the stub docker. Returns (bin directory, the file the stub records its calls to)."""
    write_executable(stack / script.name, script.read_text())
    for name in ("aws-auth.sh", "backup-lib.sh", "table-counts.sql"):
        (stack / name).write_text((AWS_TEST_DIR / name).read_text())
    bin_dir = stack.parent / "bin"
    bin_dir.mkdir()
    write_executable(bin_dir / "docker", docker_stub)
    log = stack.parent / "docker.log"
    log.write_text("")
    return bin_dir, log
