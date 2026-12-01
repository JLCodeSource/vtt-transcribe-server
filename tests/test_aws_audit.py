"""Tests for the parsing logic in deploy/aws-test/audit-lib.sh (the AWS box exposure audit).

Each check function reads the raw output of a probe on stdin and prints one `PASS|FAIL <id> <detail>` line; its exit
status is 0 for a pass and 1 for a fail. The probes themselves (nc, ssh, docker) are not run here.
"""

import subprocess
from pathlib import Path

LIB = Path(__file__).parent.parent / "deploy" / "aws-test" / "audit-lib.sh"
ALLOWED_PORTS = "22 80 443 8000"  # what docs/AWS_EDGE.md documents as open


def check(function: str, stdin: str, *args: str) -> tuple[int, str]:
    """Run one library function with stdin; return (exit status, stdout)."""
    quoted = " ".join(f"'{a}'" for a in args)
    result = subprocess.run(
        ["sh", "-c", f". '{LIB}'; {function} {quoted}"], input=stdin, capture_output=True, text=True, check=False
    )
    return result.returncode, result.stdout


def test_open_ports_pass_when_only_the_documented_ports_are_open() -> None:
    status, out = check("check_open_ports", "22\n8000\n", ALLOWED_PORTS)

    assert status == 0
    assert out.startswith("PASS ports")


def test_open_ports_pass_when_a_documented_port_is_closed() -> None:
    status, out = check("check_open_ports", "22\n", ALLOWED_PORTS)

    assert status == 0
    assert out.startswith("PASS ports")


def test_open_ports_fail_and_name_every_unexpected_port() -> None:
    status, out = check("check_open_ports", "22\n8025\n2375\n8000\n", ALLOWED_PORTS)

    assert status == 1
    assert out.startswith("FAIL ports")
    assert "8025" in out
    assert "2375" in out
    assert "8000" not in out
