"""The OpenTofu config (deploy/aws-test/tofu/main.tf) keeps the security group narrow and SSH from being world-open."""

import re

from tests import AWS_TEST_DIR

MAIN = (AWS_TEST_DIR / "tofu" / "main.tf").read_text()


def group(pattern: str, text: str) -> str:
    """The first capture group of pattern in text; fails the test with the pattern if there is no match."""
    match = re.search(pattern, text, flags=re.DOTALL)
    assert match, f"{pattern!r} not found"
    return match.group(1)


def ingress_rules() -> dict[int, str]:
    """{port: cidr_blocks expression} for every ingress block of the security group."""
    blocks = re.findall(r"ingress \{(.*?)\n  \}", MAIN, flags=re.DOTALL)
    return {int(group(r"from_port\s*=\s*(\d+)", block)): group(r"cidr_blocks\s*=\s*\[(.*?)\]", block) for block in blocks}


def test_only_ssh_edge_http_and_https_are_open_and_ssh_and_edge_are_limited_to_the_ssh_cidr() -> None:
    """Characterisation: this is the group today. 8000 goes with vtt-edge-close-ports, once Caddy fronts edge."""
    assert ingress_rules() == {
        22: "var.ssh_cidr",
        8000: "var.ssh_cidr",
        80: '"0.0.0.0/0"',
        443: '"0.0.0.0/0"',
    }


def test_ssh_cidr_has_no_world_open_default_and_rejects_0_0_0_0_slash_0() -> None:
    variable = group(r'variable "ssh_cidr" \{(.*?)\n\}', MAIN)

    assert "default" not in variable
    assert "validation" in variable
    assert "0.0.0.0/0" in variable


def test_a_rebuilt_box_gets_fail2ban_with_the_other_security_packages() -> None:
    install = next(line for line in MAIN.splitlines() if "apt-get install" in line)

    assert "fail2ban" in install
    assert "ufw" in install
    assert "unattended-upgrades" in install
