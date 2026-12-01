"""The OpenTofu config (deploy/aws-test/tofu/main.tf) keeps the security group narrow and SSH from being world-open."""

import base64
import re

from tests import AWS_TEST_DIR, HARDENING_FILES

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


def test_the_hardening_script_installs_the_security_packages() -> None:
    """user_data no longer installs them itself: the one script does, on a fresh box and on the existing one."""
    install = next(line for line in (AWS_TEST_DIR / "harden-host.sh").read_text().splitlines() if "apt-get install" in line)

    for package in ("ufw", "unattended-upgrades", "fail2ban"):
        assert package in install


def user_data() -> str:
    return group(r"user_data\s*=\s*<<-EOT\n(.*?)\n\s*EOT", MAIN)


def test_a_fresh_box_runs_the_same_harden_host_script_as_deploy_sh_with_no_address() -> None:
    """The security group is the only IP allow-list: the user's IP must not land in user_data (or in ufw)."""
    assert user_data().rstrip().endswith("./harden-host.sh")
    assert "ssh_cidr" not in user_data()
    assert "sudo ./harden-host.sh\n" in (AWS_TEST_DIR / "deploy.sh").read_text()


def test_user_data_embeds_every_file_the_script_reads_and_deploy_sh_ships_the_same() -> None:
    """The script reads its config from its own folder, so a fresh box needs all of them next to it."""
    embedded = group(r"harden_files\s*=\s*\[(.*?)\]", MAIN)
    deploy_words = re.findall(r"[\w.-]+", (AWS_TEST_DIR / "deploy.sh").read_text())  # however it spells the paths
    for name in HARDENING_FILES:
        assert f'"{name}"' in embedded, name
        assert name in deploy_words, name


def test_user_data_does_not_carry_its_own_copy_of_the_hardening() -> None:
    """ufw rules, swap and the like live in harden-host.sh only: a second copy here would drift."""
    data = user_data()

    for fragment in ("ufw allow", "ufw enable", "fallocate", "mkswap", "swapon", "/etc/fstab"):
        assert fragment not in data, fragment


def test_user_data_stays_under_the_cloud_init_size_limit() -> None:
    """EC2 user_data is limited to 16 KB; the script and config files are embedded base64-encoded."""
    encoded = sum(len(base64.b64encode((AWS_TEST_DIR / name).read_bytes())) for name in HARDENING_FILES)

    assert encoded + len(user_data()) < 14_000
