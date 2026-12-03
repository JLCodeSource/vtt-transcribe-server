"""audit.sh must fail, loudly, when the box half cannot run or stops early (ssh stubbed; never touches a real box)."""

import os
import stat
import subprocess
from pathlib import Path

from tests import AWS_TEST_DIR

AUDIT = AWS_TEST_DIR / "audit.sh"

# Stand-ins for the network tools and git, so the laptop half passes and only the ssh half varies.
STUBS = {
    "nc": "exit 1\n",  # no port answers: the scan finds nothing open
    "git": '[ "$3" = check-ignore ] && exit 0\nexit 1\n',  # .env is ignored; `git grep` finds no secret
    "curl": (
        'case "$*" in *-sI*) printf "HTTP/1.1 301 Moved\\nLocation: https://edge.example/\\n";;'
        ' *) echo "test data only";; esac\n'
    ),
    # The box half: drain the script on stdin like `sh -s` would, print $STUB_SSH_OUT, exit with $STUB_SSH_EXIT.
    "ssh": 'cat >/dev/null\n[ -n "$STUB_SSH_OUT" ] && printf "%s\\n" "$STUB_SSH_OUT"\nexit "${STUB_SSH_EXIT:-0}"\n',
}


def run_audit(tmp_path: Path, ssh_out: str = "", ssh_exit: int = 0) -> subprocess.CompletedProcess[str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in STUBS.items():
        stub = bindir / name
        stub.write_text("#!/bin/sh\n" + body)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "STUB_SSH_OUT": ssh_out,
        "STUB_SSH_EXIT": str(ssh_exit),
    }
    return subprocess.run(
        ["/bin/sh", str(AUDIT), "192.0.2.1", "/nonexistent-key"], capture_output=True, text=True, env=env, check=False
    )


def test_a_failed_ssh_connection_fails_the_audit(tmp_path: Path) -> None:
    """Seen as a risk: ssh exits 255 with nothing on stdout, the summary said '0 failed' and the exit was 0."""
    result = run_audit(tmp_path, ssh_exit=255)
    assert "FAIL box: could not run the box checks (ssh exit 255)" in result.stdout
    assert result.returncode == 1


def test_a_box_half_that_stops_early_fails_the_audit(tmp_path: Path) -> None:
    """ssh exits 0 but the script never reached its end (cut off, or a shell that died quietly): no sentinel."""
    result = run_audit(tmp_path, ssh_out="PASS sshd: ok")
    assert "FAIL box: the box checks stopped early (no 'END box' line)" in result.stdout
    assert result.returncode == 1


def test_a_remote_shell_that_exits_non_zero_fails_the_audit_even_after_some_passes(tmp_path: Path) -> None:
    """Characterisation: output before a dying remote shell is shown, and the exit status still fails the audit."""
    result = run_audit(tmp_path, ssh_out="PASS sshd: ok", ssh_exit=1)
    assert "PASS sshd: ok" in result.stdout
    assert "FAIL box: could not run the box checks (ssh exit 1)" in result.stdout
    assert "no 'END box' line" not in result.stdout  # one FAIL for the cause, not two
    assert result.returncode == 1


def test_a_complete_box_run_passes_and_the_sentinel_is_not_shown(tmp_path: Path) -> None:
    """Characterisation: the normal pass. The END line proves completeness but is not a check, so it is not counted."""
    result = run_audit(tmp_path, ssh_out="PASS sshd: ok\nEND box")
    assert "PASS sshd: ok" in result.stdout
    assert "END box" not in result.stdout
    assert "FAIL" not in result.stdout
    assert "7 passed, 0 failed" in result.stdout
    assert result.returncode == 0


def test_a_failing_box_check_still_fails_the_audit_when_the_run_completes(tmp_path: Path) -> None:
    """Characterisation: a real FAIL line from the box half (complete run) is counted and fails the audit."""
    result = run_audit(tmp_path, ssh_out="FAIL sshd: password login on\nEND box")
    assert "1 failed" in result.stdout
    assert result.returncode == 1
