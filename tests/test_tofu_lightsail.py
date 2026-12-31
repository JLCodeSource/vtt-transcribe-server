"""tofu/lightsail.tf: the Lightsail server that replaces the EC2 box, built beside it and switched to by DNS.

Bead vtt-lightsail. Off by default, so merging the config changes nothing on AWS.
"""

import re

from tests import TOFU_DIR, tofu_resource, tofu_variable

LIGHTSAIL = (TOFU_DIR / "lightsail.tf").read_text()


def block(rtype: str, name: str = "vtt") -> str:
    return tofu_resource(LIGHTSAIL, rtype, name)


def variable(name: str) -> str:
    return tofu_variable(LIGHTSAIL, name)


def test_nothing_is_built_and_dns_stays_on_ec2_until_the_operator_says_so() -> None:
    assert re.search(r"default\s*=\s*false", variable("lightsail_enabled"))
    assert re.search(r'default\s*=\s*"ec2"', variable("dns_target"))


def test_every_lightsail_resource_is_behind_the_switch() -> None:
    names = re.findall(r'^resource "(\w+)" "(\w+)"', LIGHTSAIL, flags=re.MULTILINE)

    assert names
    for rtype, name in names:
        assert re.search(r"^  count\s*=\s*local\.lightsail_count$", block(rtype, name), flags=re.MULTILINE), f"{rtype}.{name}"


def test_the_server_is_the_2_gb_ubuntu_24_plan_with_daily_snapshots() -> None:
    server = block("aws_lightsail_instance")

    assert re.search(r'blueprint_id\s*=\s*"ubuntu_24_04"', server)
    assert re.search(r"bundle_id\s*=\s*var\.lightsail_bundle_id", server)
    assert re.search(r'default\s*=\s*"small_3_0"', variable("lightsail_bundle_id"))
    assert re.search(r'type\s*=\s*"AutoSnapshot"', server)
    assert re.search(r'status\s*=\s*"Enabled"', server)


def test_the_server_is_ipv4_only_because_the_firewall_and_the_keys_name_ipv4_addresses() -> None:
    assert re.search(r'ip_address_type\s*=\s*"ipv4"', block("aws_lightsail_instance"))


def test_a_changed_first_boot_script_never_rebuilds_the_live_server() -> None:
    assert re.search(r"ignore_changes\s*=\s*\[[^\]]*user_data[^\]]*\]", block("aws_lightsail_instance"))


def test_the_firewall_opens_the_same_three_ports_with_ssh_limited_to_the_operator() -> None:
    """Lightsail opens 22 and 80 to the world by default: this resource replaces that whole list."""
    rules = {}
    for rule in re.findall(r"port_info \{(.*?)\n  \}", block("aws_lightsail_instance_public_ports"), flags=re.DOTALL):
        port = re.search(r"from_port\s*=\s*(\d+)", rule)
        cidrs = re.search(r"cidrs\s*=\s*\[(.*?)\]", rule)
        assert port
        assert cidrs
        assert re.search(rf"to_port\s*=\s*{port.group(1)}\b", rule)
        rules[int(port.group(1))] = cidrs.group(1)

    assert rules == {22: "var.ssh_cidr", 80: '"0.0.0.0/0"', 443: '"0.0.0.0/0"'}


def test_postgresql_keeps_its_own_protected_disk() -> None:
    disk = block("aws_lightsail_disk", "pgdata")

    assert re.search(r"size_in_gb\s*=\s*8\b", disk)  # the smallest Lightsail sells
    assert "prevent_destroy = true" in disk
    assert "aws_lightsail_disk.pgdata" in block("aws_lightsail_disk_attachment", "pgdata")


def test_the_address_is_static_and_shown_to_the_operator() -> None:
    assert "aws_lightsail_static_ip.vtt" in block("aws_lightsail_static_ip_attachment")
    assert re.search(r'output "lightsail_ip" \{\s*value\s*=\s*local\.lightsail_ip', LIGHTSAIL)


def test_dns_can_only_move_to_a_server_that_exists() -> None:
    body = variable("dns_target")

    assert '["ec2", "lightsail"]' in body
    assert "var.lightsail_enabled" in body
    assert re.search(r'var\.dns_target == "lightsail" \? local\.lightsail_ip : aws_eip\.vtt\.public_ip', LIGHTSAIL)


def test_no_account_id_or_address_is_written_in_the_file() -> None:
    assert not re.search(r"\b\d{12}\b", LIGHTSAIL)
    assert set(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", LIGHTSAIL)) <= {"0.0.0.0"}  # noqa: S104 (a CIDR in the config)


def granted(policy: str) -> set[str]:
    """Every action a policy block allows."""
    return {
        action for actions in re.findall(r"Action\s*=\s*\[(.*?)\]", policy) for action in re.findall(r'"([^"]+)"', actions)
    }


def box_policy(file: str, name: str) -> str:
    """The EC2 box role's inline policy of that name."""
    return tofu_resource((TOFU_DIR / file).read_text(), "aws_iam_role_policy", name)


def test_the_media_user_may_do_exactly_what_the_box_role_may_with_media() -> None:
    policy = block("aws_iam_user_policy", "media")

    assert granted(policy) == granted(box_policy("media.tf", "media"))
    assert '"${module.media_bucket.arn}/users/*"' in policy
    assert '"s3:prefix" = ["users/*"]' in policy
    assert "backups_bucket" not in policy  # the app's key cannot read a database dump
    assert "aws_iam_user.media[0].name" in policy


def test_the_ops_user_may_do_exactly_what_the_box_role_may_with_backups_and_metrics() -> None:
    policy = block("aws_iam_user_policy", "ops")

    assert granted(policy) == granted(box_policy("backups.tf", "backups")) | granted(box_policy("monitoring.tf", "monitor"))
    assert '"cloudwatch:namespace" = "VTT/Box"' in policy
    assert "Delete" not in policy
    assert "media_bucket" not in policy
    assert "aws_iam_user.ops[0].name" in policy


def test_every_statement_works_only_from_the_servers_own_address() -> None:
    """Lightsail has no instance role, so these are long-lived keys: a stolen one must be useless anywhere else."""
    # a list comprehension, not a template: with the server off its address is null, and a null in a template fails the plan
    address = 'from_the_server = { "aws:SourceIp" = [for ip in aws_lightsail_static_ip.vtt[*].ip_address : "${ip}/32"] }'
    assert address in LIGHTSAIL
    for name in ("media", "ops"):
        policy = block("aws_iam_user_policy", name)
        statements = policy.count('Effect   = "Allow"') + policy.count('Effect    = "Allow"')
        assert statements >= 2
        assert policy.count("IpAddress") == statements, name


def test_no_access_key_is_made_here_because_its_secret_would_sit_in_the_state() -> None:
    assert 'resource "aws_iam_access_key"' not in LIGHTSAIL
