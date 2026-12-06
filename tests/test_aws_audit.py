"""Tests for the parsing logic in deploy/aws-test/audit-lib.sh (the AWS box exposure audit).

Each check function reads the raw output of a probe on stdin and prints one `PASS|FAIL <id> <detail>` line; its exit
status is 0 for a pass and 1 for a fail. The probes themselves (nc, ssh, docker) are not run here.
"""

import re
import subprocess
from urllib.parse import urlparse

import pytest
import yaml

from tests import AWS_TEST_DIR, EDGE_COMPOSE, PROD_COMPOSE

LIB = AWS_TEST_DIR / "audit-lib.sh"
ALLOWED_PORTS = "22 80 443"  # what docs/AWS_EDGE.md documents as open: edge is reached only through Caddy


def check(function: str, stdin: str, *args: str) -> tuple[int, str]:
    """Run one library function with stdin; return (exit status, stdout)."""
    result = subprocess.run(
        ["/bin/sh", "-c", '. "$0"; "$@"', str(LIB), function, *args],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, result.stdout


def test_open_ports_pass_when_only_the_documented_ports_are_open() -> None:
    status, out = check("check_open_ports", "22\n80\n443\n", ALLOWED_PORTS)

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
    assert "8000" in out  # edge's port is no longer documented: a reopened security-group rule must fail the scan
    assert "22" not in out.split("documented:")[1]


def test_the_default_allowed_ports_are_ssh_http_and_https_only() -> None:
    """audit.sh and audit-box.sh read this default: 8000 in it would let a reopened rule pass."""
    result = subprocess.run(
        ["/bin/sh", "-c", '. "$0"; echo "$AUDIT_ALLOWED_PORTS"', str(LIB)], capture_output=True, text=True, check=False
    )

    assert result.stdout.strip() == "22 80 443"


SSHD_HARDENED = """usepam yes
permitrootlogin no
pubkeyauthentication yes
passwordauthentication no
kbdinteractiveauthentication no
permitemptypasswords no
"""


def test_sshd_passes_when_key_only_and_root_login_is_off() -> None:
    status, out = check("check_sshd", SSHD_HARDENED)

    assert status == 0
    assert out.startswith("PASS ssh")


def test_sshd_fails_when_passwords_are_allowed() -> None:
    status, out = check("check_sshd", SSHD_HARDENED.replace("passwordauthentication no", "passwordauthentication yes"))

    assert status == 1
    assert out.startswith("FAIL ssh")
    assert "passwordauthentication" in out


def test_sshd_fails_when_root_may_log_in_with_a_key() -> None:
    status, out = check("check_sshd", SSHD_HARDENED.replace("permitrootlogin no", "permitrootlogin without-password"))

    assert status == 1
    assert "permitrootlogin" in out


def test_sshd_fails_when_a_required_setting_is_missing() -> None:
    status, out = check("check_sshd", "usepam yes\n")

    assert status == 1
    assert "kbdinteractiveauthentication" in out


SS_LISTEN = """LISTEN 0      4096      127.0.0.54:53    0.0.0.0:*
LISTEN 0      4096       127.0.0.1:8000  0.0.0.0:*
LISTEN 0      4096   127.0.0.53%lo:53    0.0.0.0:*
LISTEN 0      4096         0.0.0.0:22    0.0.0.0:*
LISTEN 0      4096       127.0.0.1:8025  0.0.0.0:*
LISTEN 0      4096            [::]:22       [::]:*
LISTEN 0      4096           [::1]:631      [::]:*
"""


def test_listeners_pass_when_only_documented_ports_face_the_network() -> None:
    status, out = check("check_listeners", SS_LISTEN, ALLOWED_PORTS)

    assert status == 0
    assert out.startswith("PASS listeners")


SS_LISTEN_HTTPS = SS_LISTEN + "LISTEN 0 4096 0.0.0.0:80 0.0.0.0:*\nLISTEN 0 4096 0.0.0.0:443 0.0.0.0:*\n"


def test_listeners_pass_when_caddy_listens_on_the_required_web_ports() -> None:
    status, out = check("check_listeners", SS_LISTEN_HTTPS, ALLOWED_PORTS, "80 443")

    assert status == 0
    assert out.startswith("PASS listeners")


@pytest.mark.parametrize("bind", ["*", "[::]", "172.31.5.9"])
def test_listeners_fail_when_the_edge_port_listens_beyond_loopback(bind: str) -> None:
    """Edge is loopback-only (an ssh tunnel); a compose change that republishes 8000 widely must fail the audit."""
    ss = SS_LISTEN_HTTPS + f"LISTEN 0 4096 {bind}:8000 0.0.0.0:*\n"

    status, out = check("check_listeners", ss, ALLOWED_PORTS, "80 443")

    assert status == 1
    assert "8000" in out


@pytest.mark.parametrize("down", ["80", "443"])
def test_listeners_fail_when_a_required_web_port_is_not_listening(down: str) -> None:
    """A stopped or crashed Caddy leaves the box with no HTTPS front: the audit must say so."""
    ss = "".join(line for line in SS_LISTEN_HTTPS.splitlines(keepends=True) if f"0.0.0.0:{down} " not in line)

    status, out = check("check_listeners", ss, ALLOWED_PORTS, "80 443")

    assert status == 1
    assert out.startswith("FAIL listeners")
    assert f"not listening: {down}" in out


def test_listeners_fail_when_mailpit_is_bound_to_every_interface() -> None:
    status, out = check("check_listeners", SS_LISTEN.replace("127.0.0.1:8025", "0.0.0.0:8025"), ALLOWED_PORTS)

    assert status == 1
    assert out.startswith("FAIL listeners")
    assert "8025" in out


def test_listeners_fail_on_a_wildcard_ipv6_listener() -> None:
    status, out = check("check_listeners", SS_LISTEN + "LISTEN 0 4096 [::]:2375 [::]:*\n", ALLOWED_PORTS)

    assert status == 1
    assert "2375" in out


CONTAINER_OK = (
    "/vtt-edge-server-1 priv=false net=vtt-edge_default pid= capadd=[] "
    "mounts=/var/lib/docker/volumes/vtt-edge_data/_data->/data \n"
    "/vtt-edge-mailpit-1 priv=false net=vtt-edge_default pid= capadd=[] mounts=\n"
)


def test_containers_pass_when_unprivileged_and_without_the_docker_socket() -> None:
    status, out = check("check_containers", CONTAINER_OK)

    assert status == 0
    assert out.startswith("PASS containers")


def test_containers_fail_when_privileged() -> None:
    status, out = check("check_containers", CONTAINER_OK.replace("priv=false", "priv=true", 1))

    assert status == 1
    assert "vtt-edge-server-1" in out
    assert "privileged" in out


def test_containers_fail_when_the_docker_socket_is_mounted() -> None:
    bad = CONTAINER_OK.replace("mounts=\n", "mounts=/var/run/docker.sock->/var/run/docker.sock \n")
    status, out = check("check_containers", bad)

    assert status == 1
    assert "vtt-edge-mailpit-1" in out
    assert "docker.sock" in out


@pytest.mark.parametrize(
    ("good", "bad", "reported"),
    [
        ("net=vtt-edge_default", "net=host", "net=host"),
        ("pid=", "pid=host", "pid=host"),
        ("capadd=[]", "capadd=[SYS_ADMIN]", "capadd=[SYS_ADMIN]"),
    ],
)
def test_containers_fail_on_host_network_host_pid_or_added_capabilities(good: str, bad: str, reported: str) -> None:
    status, out = check("check_containers", CONTAINER_OK.replace(good, bad, 1))

    assert status == 1
    assert reported in out


PINNED = "axllent/mailpit:v1.21"


def test_images_pass_for_our_ghcr_images_and_the_pinned_mailpit() -> None:
    images = "ghcr.io/jlcodesource/vtt-transcribe-server:edge-local\naxllent/mailpit:v1.21\n"
    status, out = check("check_images", images, PINNED)

    assert status == 0
    assert out.startswith("PASS images")


def test_images_pass_for_a_digest_pinned_rollback() -> None:
    status, out = check("check_images", "ghcr.io/jlcodesource/vtt-transcribe-server@sha256:" + "a" * 64 + "\n", PINNED)

    assert status == 0
    assert out.startswith("PASS images")


def test_images_fail_for_a_foreign_or_unpinned_image() -> None:
    for image in ("evil/vtt-transcribe-server:edge", "axllent/mailpit:latest", "ghcr.io/jlcodesource.evil.io/x:1"):
        status, out = check("check_images", f"{image}\n", PINNED)

        assert status == 1, image
        assert image in out


def test_the_audit_allows_the_pinned_caddy_image_by_default() -> None:
    """compose runs Caddy now (no profile), so `compose config --images` lists it: it must be in the pinned list."""
    shell = f'. "{LIB}"; printf %s "$AUDIT_PINNED_IMAGES"'
    pinned = subprocess.run(["/bin/sh", "-c", shell], capture_output=True, text=True, check=True).stdout.split()
    compose = yaml.safe_load(EDGE_COMPOSE.read_text())

    assert compose["services"]["caddy"]["image"] in pinned


PROD_PINNED = "postgres:16.9-alpine"


def test_prod_images_pass_for_a_pinned_release_of_the_local_variant_and_the_pinned_database() -> None:
    images = "ghcr.io/jlcodesource/vtt-transcribe-server:0.2.2-local\npostgres:16.9-alpine\n"
    status, out = check("check_prod_images", images, PROD_PINNED)

    assert status == 0
    assert out.startswith("PASS prod-images")


def test_prod_images_pass_for_a_digest_pin() -> None:
    status, _ = check("check_prod_images", "ghcr.io/jlcodesource/vtt-transcribe-server@sha256:" + "b" * 64 + "\n", PROD_PINNED)

    assert status == 0


@pytest.mark.parametrize(
    "image",
    [
        "ghcr.io/jlcodesource/vtt-transcribe-server:edge-local",  # edge moves on every push to main
        "ghcr.io/jlcodesource/vtt-transcribe-server:edge",
        "ghcr.io/jlcodesource/vtt-transcribe-server:latest",
        "ghcr.io/jlcodesource/vtt-transcribe-server:0.2.2",  # the lean image has no model
        "ghcr.io/jlcodesource/vtt-transcribe-server:",
        "postgres:latest",
        "postgres:16",
    ],
)
def test_prod_images_fail_for_a_moving_or_unpinned_image(image: str) -> None:
    status, out = check("check_prod_images", f"{image}\n", PROD_PINNED)

    assert status == 1
    assert out.startswith("FAIL prod-images")
    assert image in out


def test_the_audit_allows_the_pinned_postgres_image_by_default() -> None:
    shell = f'. "{LIB}"; printf %s "$AUDIT_PINNED_IMAGES"'
    pinned = subprocess.run(["/bin/sh", "-c", shell], capture_output=True, text=True, check=True).stdout.split()

    assert yaml.safe_load(PROD_COMPOSE.read_text())["services"]["db"]["image"] in pinned


@pytest.mark.parametrize("host", ["smtp.example.test", "email-smtp.eu-west-2.amazonaws.com", "10.0.0.5"])
def test_prod_smtp_passes_for_a_real_server(host: str) -> None:
    status, out = check("check_prod_smtp", f"{host}\n")

    assert status == 0
    assert out.startswith("PASS prod-smtp")


@pytest.mark.parametrize("host", ["", "mailpit", "Mailpit", "localhost", "127.0.0.1", "::1", "mailhog"])
def test_prod_smtp_fails_for_a_missing_host_or_a_local_sink(host: str) -> None:
    status, out = check("check_prod_smtp", f"{host}\n")

    assert status == 1
    assert out.startswith("FAIL prod-smtp")


def test_prod_smtp_reads_the_last_value_like_docker_compose() -> None:
    """make-env.sh leaves an empty placeholder and the operator appends the real value: compose uses the last one."""
    status, out = check("check_prod_smtp", "\nsmtp-relay.example.test\n")

    assert status == 0, out


def test_prod_smtp_fails_when_a_later_line_empties_the_host_again() -> None:
    status, out = check("check_prod_smtp", "smtp-relay.example.test\n\n")

    assert status == 1, out


def test_prod_smtp_fails_when_the_variable_is_absent_altogether() -> None:
    status, out = check("check_prod_smtp", "")

    assert status == 1
    assert "not set" in out


def test_prod_oauth_passes_when_no_provider_is_configured() -> None:
    """OAuth is optional: both providers off is a valid production."""
    status, out = check("check_prod_oauth", "google unset unset\ngithub unset unset\n")

    assert status == 0, out
    assert out.startswith("PASS prod-oauth")
    assert "google off" in out
    assert "github off" in out


def test_prod_oauth_passes_when_a_provider_has_its_id_and_secret() -> None:
    status, out = check("check_prod_oauth", "google set set\ngithub unset unset\n")

    assert status == 0, out
    assert "google on" in out
    assert "github off" in out


@pytest.mark.parametrize("provider", ["google", "github"])
def test_prod_oauth_fails_when_a_provider_has_an_id_but_no_secret(provider: str) -> None:
    """The server then leaves the provider off without a word: the maintainer thinks sign-in works and it does not."""
    status, out = check("check_prod_oauth", f"{provider} set unset\n")

    assert status == 1
    assert out.startswith("FAIL prod-oauth")
    assert provider in out
    assert "secret" in out


def test_prod_oauth_names_every_incomplete_provider() -> None:
    status, out = check("check_prod_oauth", "google set unset\ngithub set unset\n")

    assert status == 1
    assert "google" in out
    assert "github" in out


MODES_OK = """600 /home/ubuntu/vtt-edge/.env
664 /home/ubuntu/vtt-edge/compose.yml
775 /home/ubuntu/vtt-edge/update.sh
700 /home/ubuntu/.ssh
600 /home/ubuntu/.ssh/authorized_keys
"""


def test_modes_pass_when_secrets_are_private_and_nothing_is_world_writable() -> None:
    status, out = check("check_modes", MODES_OK)

    assert status == 0
    assert out.startswith("PASS modes")


CADDY_KEY = "/var/lib/docker/volumes/vtt-edge_caddy_data/_data/caddy/certificates/acme/edge.example.test/edge.example.test.key"


def test_modes_pass_when_the_caddy_data_volume_is_not_world_writable_and_keys_are_private() -> None:
    status, out = check("check_modes", MODES_OK + f"755 /var/lib/docker/volumes/vtt-edge_caddy_data/_data\n600 {CADDY_KEY}\n")

    assert status == 0, out


def test_modes_fail_when_a_certificate_private_key_is_readable_by_others() -> None:
    status, out = check("check_modes", MODES_OK + f"644 {CADDY_KEY}\n")

    assert status == 1
    assert ".key" in out


def test_modes_fail_when_the_caddy_data_volume_is_world_writable() -> None:
    status, out = check("check_modes", MODES_OK + "777 /var/lib/docker/volumes/vtt-edge_caddy_data/_data\n")

    assert status == 1
    assert "caddy_data" in out


def test_the_box_audit_probes_the_caddy_volume_and_requires_the_web_ports() -> None:
    script = (AWS_TEST_DIR / "audit-box.sh").read_text()

    assert "vtt-edge_caddy_data" in script
    assert '"80 443"' in script


def test_modes_pass_when_the_public_release_tag_files_are_group_writable() -> None:
    """prod-release.env (in the repo) and .release.env (the applied tag) hold no secret: only `.env` itself must be 600."""
    tags = "664 /home/ubuntu/vtt-edge/prod-release.env\n644 /home/ubuntu/vtt-edge/.release.env\n"
    status, out = check("check_modes", MODES_OK + tags)

    assert status == 0, out


def test_modes_fail_when_the_env_file_is_readable_by_others() -> None:
    status, out = check("check_modes", MODES_OK.replace("600 /home/ubuntu/vtt-edge/.env", "644 /home/ubuntu/vtt-edge/.env"))

    assert status == 1
    assert "/home/ubuntu/vtt-edge/.env" in out


def test_modes_fail_when_the_update_script_is_world_writable() -> None:
    status, out = check(
        "check_modes", MODES_OK.replace("775 /home/ubuntu/vtt-edge/update.sh", "777 /home/ubuntu/vtt-edge/update.sh")
    )

    assert status == 1
    assert "update.sh" in out


def test_modes_fail_when_the_ssh_directory_is_open() -> None:
    status, out = check("check_modes", MODES_OK.replace("700 /home/ubuntu/.ssh\n", "755 /home/ubuntu/.ssh\n"))

    assert status == 1
    assert "/home/ubuntu/.ssh" in out


SWAP_OK = "/swapfile file 2147479552 0 -2\n"


def test_swap_passes_when_a_two_gigabyte_swap_file_is_active() -> None:
    status, out = check("check_swap", SWAP_OK)

    assert status == 0
    assert out.startswith("PASS swap")


def test_swap_fails_when_no_swap_is_active() -> None:
    status, out = check("check_swap", "")

    assert status == 1
    assert out.startswith("FAIL swap")


def test_swap_fails_when_the_swap_is_too_small_to_help() -> None:
    status, out = check("check_swap", "/swapfile file 268435456 0 -2\n")

    assert status == 1
    assert "256" in out


DAEMON_JSON = """{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "3" }
}
"""


def test_docker_logs_pass_when_the_daemon_rotates_json_file_logs() -> None:
    status, out = check("check_docker_logs", DAEMON_JSON)

    assert status == 0
    assert out.startswith("PASS docker-logs")


@pytest.mark.parametrize("missing", ["max-size", "max-file", "json-file"])
def test_docker_logs_fail_when_a_rotation_setting_is_missing(missing: str) -> None:
    status, out = check("check_docker_logs", DAEMON_JSON.replace(missing, "other"))

    assert status == 1
    assert out.startswith("FAIL docker-logs")
    assert missing in out


def test_docker_logs_fail_when_there_is_no_daemon_config() -> None:
    status, out = check("check_docker_logs", "")

    assert status == 1
    assert out.startswith("FAIL docker-logs")


UNATTENDED_OK = """APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
apt-daily-upgrade.timer active
unattended-upgrades installed
"""


def test_unattended_upgrades_pass_when_enabled_installed_and_scheduled() -> None:
    status, out = check("check_unattended_upgrades", UNATTENDED_OK)

    assert status == 0
    assert out.startswith("PASS updates")


@pytest.mark.parametrize(
    ("good", "bad", "reported"),
    [
        ('Unattended-Upgrade "1"', 'Unattended-Upgrade "0"', "Unattended-Upgrade"),
        ('Update-Package-Lists "1"', 'Update-Package-Lists "0"', "Update-Package-Lists"),
        ("timer active", "timer inactive", "apt-daily-upgrade.timer"),
        ("unattended-upgrades installed", "unattended-upgrades not-installed", "unattended-upgrades package"),
    ],
)
def test_unattended_upgrades_fail_when_a_part_is_off(good: str, bad: str, reported: str) -> None:
    status, out = check("check_unattended_upgrades", UNATTENDED_OK.replace(good, bad))

    assert status == 1
    assert out.startswith("FAIL updates")
    assert reported in out


def test_unattended_upgrades_fail_when_the_apt_settings_are_absent() -> None:
    status, out = check("check_unattended_upgrades", "apt-daily-upgrade.timer active\nunattended-upgrades installed\n")

    assert status == 1
    assert "Unattended-Upgrade" in out


F2B_STATUS = """Status
|- Number of jail:	1
`- Jail list:	sshd
"""


def test_fail2ban_passes_when_the_sshd_jail_is_running() -> None:
    status, out = check("check_fail2ban", F2B_STATUS)

    assert status == 0
    assert out.startswith("PASS fail2ban")


def test_fail2ban_fails_when_sshd_is_not_among_the_jails() -> None:
    status, out = check("check_fail2ban", F2B_STATUS.replace("sshd", "recidive"))

    assert status == 1
    assert out.startswith("FAIL fail2ban")
    assert "sshd" in out


def test_fail2ban_fails_when_the_daemon_does_not_answer() -> None:
    """`fail2ban-client status` prints nothing on stdout when the daemon is down."""
    status, out = check("check_fail2ban", "")

    assert status == 1
    assert out.startswith("FAIL fail2ban")


UFW_HEADER = """Status: active
Logging: on (low)
Default: deny (incoming), allow (outgoing), disabled (routed)
New profiles: skip

To                         Action      From
--                         ------      ----
"""
UFW_RULES = ["22/tcp LIMIT IN Anywhere", "80/tcp ALLOW IN Anywhere", "443/tcp ALLOW IN Anywhere"]
UFW_PORTS = "22 80 443"  # the host firewall has rules for these only; published ports bypass ufw (the group gates them)


def ufw(*rules: str, header: str = UFW_HEADER) -> str:
    """`ufw status verbose` output with the given rules (the default set is the intended hardening)."""
    return header + "\n".join(rules or UFW_RULES) + "\n"


def test_ufw_passes_when_deny_by_default_ssh_is_rate_limited_and_only_web_ports_are_open() -> None:
    rules = ufw(*UFW_RULES, "22/tcp (v6) LIMIT IN Anywhere (v6)", "80/tcp (v6) ALLOW IN Anywhere (v6)")
    status, out = check("check_ufw", rules, UFW_PORTS)

    assert status == 0
    assert out.startswith("PASS ufw")


def test_ufw_fails_when_inactive() -> None:
    status, out = check("check_ufw", "Status: inactive\n", UFW_PORTS)

    assert status == 1
    assert "inactive" in out


def test_ufw_fails_when_incoming_is_not_denied_by_default() -> None:
    status, out = check("check_ufw", ufw(header=UFW_HEADER.replace("deny (incoming)", "allow (incoming)")), UFW_PORTS)

    assert status == 1
    assert "default" in out


def test_ufw_fails_when_ssh_is_allowed_but_not_rate_limited() -> None:
    status, out = check("check_ufw", ufw("22/tcp ALLOW IN Anywhere", *UFW_RULES[1:]), UFW_PORTS)

    assert status == 1
    assert "22" in out
    assert "limit" in out


def test_ufw_fails_when_there_is_no_ssh_rule() -> None:
    status, out = check("check_ufw", ufw(*UFW_RULES[1:]), UFW_PORTS)

    assert status == 1
    assert "22" in out


@pytest.mark.parametrize("port", ["8000", "2375"])
def test_ufw_fails_on_a_port_that_is_not_documented(port: str) -> None:
    status, out = check("check_ufw", ufw(*UFW_RULES, f"{port}/tcp ALLOW IN Anywhere"), UFW_PORTS)

    assert status == 1
    assert port in out


def test_banner_passes_with_a_note_while_edge_is_in_maintenance() -> None:
    """In maintenance Caddy serves its own page instead of the app, so there is no app banner to find."""
    page = '<html><body class="prod" data-vtt-maintenance><h1>vtt-transcribe</h1></body></html>'
    status, out = check("check_banner", page)

    assert status == 0, out
    assert "maintenance" in out


def test_banner_passes_on_edges_maintenance_page_which_says_test_environment() -> None:
    page = '<html><body class="edge" data-vtt-maintenance><p>This is the test environment.</p></body></html>'
    status, out = check("check_banner", page)

    assert status == 0, out
    assert "maintenance" in out


def test_banner_passes_when_the_page_says_test_data() -> None:
    status, out = check("check_banner", "<html><body><p>Test data only: not production</p></body></html>")

    assert status == 0
    assert out.startswith("PASS banner")


@pytest.mark.parametrize("page", ["", "<html><body>vtt</body></html>"])
def test_banner_fails_when_the_page_is_missing_or_has_no_banner(page: str) -> None:
    status, out = check("check_banner", page)

    assert status == 1
    assert out.startswith("FAIL banner")


def test_plain_http_passes_when_it_only_redirects_to_https() -> None:
    status, out = check(
        "check_http_redirect", "HTTP/1.1 308 Permanent Redirect\r\nLocation: https://edge.example.test/\r\n\r\n"
    )

    assert status == 0
    assert out.startswith("PASS http-redirect")


@pytest.mark.parametrize(
    "headers",
    [
        "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n",
        "HTTP/1.1 301 Moved Permanently\r\nLocation: http://edge.example.test/\r\n\r\n",
        "",
    ],
)
def test_plain_http_fails_when_it_serves_content_or_does_not_answer(headers: str) -> None:
    status, out = check("check_http_redirect", headers)

    assert status == 1
    assert out.startswith("FAIL http-redirect")


@pytest.mark.parametrize("host", ["vtt-transcribe.co.uk", "www.vtt-transcribe.co.uk"])
def test_the_redirect_verdict_names_the_host_it_probed(host: str) -> None:
    ok_status, ok = check("check_http_redirect", "HTTP/1.1 308 Permanent Redirect\r\nLocation: https://x.test/\r\n\r\n", host)
    bad_status, bad = check("check_http_redirect", "HTTP/1.1 200 OK\r\n\r\n", host)

    assert ok_status == 0
    assert host in ok
    assert bad_status == 1
    assert bad.startswith("FAIL http-redirect")
    assert host in bad


def test_the_laptop_audit_checks_the_redirect_for_the_apex_www_and_edge() -> None:
    """Production's apex and www are redirected by Caddy like edge; each is probed, not only the edge name."""
    audit = (AWS_TEST_DIR / "audit.sh").read_text()

    default = re.search(r"AUDIT_REDIRECT_HOSTS:-([^}]+)\}", audit)
    assert default
    # the first entry is the edge host variable; the others are the literal production hostnames
    assert default.group(1).split()[1:] == ["vtt-transcribe.co.uk", "www.vtt-transcribe.co.uk"]
    assert re.search(r'check_http_redirect "\$\w+"', audit)


def test_the_laptop_probes_go_to_the_edge_hostname_not_the_ip_and_port_8000() -> None:
    """The banner and redirect probes use the public name through Caddy; :8000 is closed."""
    audit = (AWS_TEST_DIR / "audit.sh").read_text()

    default = re.search(r'EDGE_URL="\$\{AUDIT_EDGE_URL:-([^}]+)\}"', audit)
    assert default
    url = urlparse(default.group(1))
    assert (url.scheme, url.netloc, url.path) == ("https", "edge.vtt-transcribe.co.uk", "/")
    assert "check_banner" in audit
    assert "check_http_redirect" in audit
    assert "$HOST:8000" not in audit


SITES = ["prod", "edge"]


@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize(("state", "meaning"), [("on", "503 everywhere but /health"), ("off", "served normally")])
def test_maintenance_reports_each_sites_state_caddy_runs_with(site: str, state: str, meaning: str) -> None:
    """stdin: the site's switch inside the running Caddy; arguments: the site, its key in .env, and VTT_MAINTENANCE."""
    status, out = check("check_maintenance", f"{state}\n", site, state, "")

    assert status == 0, out
    assert out.startswith(f"PASS maintenance-{site}: {state}")
    assert meaning in out


@pytest.mark.parametrize("site", SITES)
def test_maintenance_treats_an_unset_switch_as_off_like_compose_and_the_caddyfile(site: str) -> None:
    status, out = check("check_maintenance", "\n", site, "", "")

    assert status == 0, out
    assert out.startswith(f"PASS maintenance-{site}: off")


def test_maintenance_falls_back_to_the_single_switch_when_the_site_key_is_unset() -> None:
    """Compose does the same: a box that only has VTT_MAINTENANCE=on has both sites in maintenance."""
    status, out = check("check_maintenance", "on\n", "edge", "", "on")

    assert status == 0, out
    assert out.startswith("PASS maintenance-edge: on")


def test_maintenance_prefers_the_site_key_over_the_single_switch() -> None:
    """Production is open (PROD=off) while the old key still says on: Caddy runs with off, so this is a pass."""
    status, out = check("check_maintenance", "off\n", "prod", "off", "on")

    assert status == 0, out
    assert out.startswith("PASS maintenance-prod: off")


@pytest.mark.parametrize("site", SITES)
def test_maintenance_fails_when_caddy_has_not_picked_up_the_switch_yet(site: str) -> None:
    """.env says on, but Caddy still runs with off: the site is not in maintenance until update.sh recreates Caddy."""
    status, out = check("check_maintenance", "off\n", site, "on", "")

    assert status == 1
    assert out.startswith(f"FAIL maintenance-{site}")
    assert "./update.sh" in out


def test_maintenance_fails_for_a_caddy_created_before_the_site_keys_existed() -> None:
    """Such a Caddy has no VTT_MAINTENANCE_PROD at all (printenv prints nothing) while .env asks for on."""
    status, out = check("check_maintenance", "", "prod", "on", "")

    assert status == 1
    assert out.startswith("FAIL maintenance-prod")


def test_maintenance_fails_when_only_one_site_has_drifted() -> None:
    """Each site is judged on its own: edge agrees, production does not."""
    assert check("check_maintenance", "on\n", "edge", "on", "")[0] == 0
    assert check("check_maintenance", "on\n", "prod", "off", "")[0] == 1


@pytest.mark.parametrize("value", ["ON", "yes", "true", "1"])
def test_maintenance_fails_for_a_value_that_is_neither_on_nor_off(value: str) -> None:
    """Only "on" switches the Caddyfile on: anything else would silently leave the site open."""
    status, out = check("check_maintenance", f"{value}\n", "prod", value, "")

    assert status == 1
    assert out.startswith("FAIL maintenance-prod")
    assert value in out


# ---- user-data-off-root (vtt-storage-capacity): no user data on the box's OS drive ----

OFF_ROOT = "pgdata-mount /srv/vtt-pgdata\ndb-source bind:/srv/vtt-pgdata/pgdata\nmedia-store s3\nold-volumes \nstale-cache 0\n"


def test_user_data_off_root_passes_when_the_database_is_on_its_volume_and_media_in_s3() -> None:
    status, out = check("check_user_data_off_root", OFF_ROOT)

    assert status == 0, out
    assert out.startswith("PASS user-data-off-root")


@pytest.mark.parametrize(
    ("line", "replacement", "reason"),
    [
        ("pgdata-mount /srv/vtt-pgdata", "pgdata-mount /", "the root disk"),
        ("pgdata-mount /srv/vtt-pgdata", "pgdata-mount missing", "not mounted"),
        ("db-source bind:/srv/vtt-pgdata/pgdata", "db-source volume:/var/lib/docker/volumes/x/_data", "Docker volume"),
        ("media-store s3", "media-store local", "local"),
        ("old-volumes ", "old-volumes vtt-prod_pgdata vtt-prod_uploads", "vtt-prod_pgdata"),
        ("stale-cache 0", "stale-cache 3", "3 cached file"),
    ],
)  # fmt: skip
def test_user_data_off_root_fails_and_says_why(line: str, replacement: str, reason: str) -> None:
    status, out = check("check_user_data_off_root", OFF_ROOT.replace(line, replacement))

    assert status == 1
    assert out.startswith("FAIL user-data-off-root")
    assert reason in out


GUARD = "-N DOCKER-USER\n-A DOCKER-USER -d 169.254.169.254/32 -j VTT-IMDS\n-A DOCKER-USER -j RETURN\n"
GUARD_CHAIN = (
    "-N VTT-IMDS\n-A VTT-IMDS -s 172.31.41.20/32 -j RETURN\n-A VTT-IMDS -s 172.31.42.20/32 -j RETURN\n-A VTT-IMDS -j DROP\n"
)


def test_imds_guard_passes_when_docker_user_jumps_to_a_chain_ending_in_drop() -> None:
    status, out = check("check_imds_guard", GUARD + GUARD_CHAIN)

    assert status == 0, out
    assert out.startswith("PASS imds-guard")


@pytest.mark.parametrize(
    "rules",
    [
        GUARD_CHAIN,  # no jump: every container reaches the role
        GUARD,  # jump into a missing chain
        GUARD + GUARD_CHAIN.replace("-A VTT-IMDS -j DROP\n", ""),  # nothing dropped
        GUARD + GUARD_CHAIN.replace("172.31.42.20/32 -j RETURN", "172.31.40.0/24 -j RETURN"),  # edge let through
    ],
)
def test_imds_guard_fails_when_any_other_container_could_reach_the_role(rules: str) -> None:
    status, out = check("check_imds_guard", rules)

    assert status == 1
    assert out.startswith("FAIL imds-guard")


# ---- prod-admin: production needs an active administrator to approve sign-ups ----------------------------------

LISTING = "1\talice@example.com\tadmin\n2\tbob@example.com\t\n3\tcarol@example.com\tpending\n"


def test_prod_admin_passes_and_counts_active_administrators() -> None:
    status, out = check("check_prod_admin", LISTING + "4\tdave@example.com\tadmin\n")

    assert status == 0, out
    assert out.startswith("PASS prod-admin")
    assert "2 active administrator" in out


def test_prod_admin_never_prints_an_address() -> None:
    _, out = check("check_prod_admin", LISTING)

    assert "example.com" not in out


@pytest.mark.parametrize(
    "listing",
    [
        "2\tbob@example.com\t\n3\tcarol@example.com\tpending\n",
        "1\talice@example.com\tadmin inactive\n",
        "7\tadmin@example.com\t\n",
        "",
    ],
    ids=["no administrator", "only an inactive one", "an address that merely says admin", "nothing readable"],
)
def test_prod_admin_fails_while_production_has_no_active_administrator(listing: str) -> None:
    status, out = check("check_prod_admin", listing)

    assert status == 1
    assert out.startswith("FAIL prod-admin")
    assert "manage promote" in out
    assert "example.com" not in out


def test_prod_admin_ignores_lines_that_are_not_account_rows() -> None:
    """A log line or traceback on stdout is not an administrator."""
    status, out = check("check_prod_admin", "INFO admin ready\nTraceback (most recent call last):\n")

    assert status == 1
    assert out.startswith("FAIL prod-admin")
