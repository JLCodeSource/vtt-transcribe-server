"""Tests for deploy/aws-test/make-env.sh: the host-side generator of the edge stack's .env (secrets never leave the box)."""

import base64
import os
import subprocess
from pathlib import Path

from tests import AWS_TEST_DIR

SCRIPT = AWS_TEST_DIR / "make-env.sh"


def run(directory: Path, host: str = "203.0.113.7", **env: str) -> dict[str, str]:
    """Run make-env.sh in directory (with extra environment variables) and return the parsed .env."""
    subprocess.run([str(SCRIPT), host, str(directory)], check=True, capture_output=True, env={**os.environ, **env})
    lines = (directory / ".env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


def seed_env(directory: Path, text: str) -> None:
    """Leave a .env as an earlier run (or the operator) would: private, with this content."""
    (directory / ".env").write_text(text)
    os.chmod(directory / ".env", 0o600)


def fill_in(directory: Path, **values: str) -> None:
    """Do what the operator does on the box: replace the empty placeholder line of each key with a value."""
    text = (directory / ".env").read_text()
    for key, value in values.items():
        assert f"{key}=\n" in text, key
        text = text.replace(f"{key}=\n", f"{key}={value}\n")
    (directory / ".env").write_text(text)


def test_creates_private_env_with_generated_secrets(tmp_path: Path) -> None:
    env = run(tmp_path)

    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600
    assert len(env["SECRET_KEY"]) == 64
    assert len(env["SESSION_SECRET"]) == 64
    assert env["SECRET_KEY"] != env["SESSION_SECRET"]
    assert len(base64.urlsafe_b64decode(env["ENCRYPTION_KEY"])) == 32  # a valid Fernet key


def test_points_urls_at_the_host_and_mail_at_mailpit(tmp_path: Path) -> None:
    env = run(tmp_path, "203.0.113.7")

    assert env["FRONTEND_URL"] == "http://203.0.113.7:8000"
    assert env["VTT_PUBLIC_URL"] == "http://203.0.113.7:8000"
    assert env["SMTP_HOST"] == "mailpit"
    assert env["SMTP_STARTTLS"] == "false"
    assert env["ENVIRONMENT"] == "staging"


def test_rerun_keeps_existing_secrets(tmp_path: Path) -> None:
    first = run(tmp_path)
    second = run(tmp_path)

    for key in ("SECRET_KEY", "SESSION_SECRET", "ENCRYPTION_KEY"):
        assert second[key] == first[key]


def test_rerun_adds_missing_keys_without_touching_the_rest(tmp_path: Path) -> None:
    seed_env(tmp_path, "SECRET_KEY=keepme\n")

    env = run(tmp_path)

    assert env["SECRET_KEY"] == "keepme"
    assert len(env["SESSION_SECRET"]) == 64
    assert env["SMTP_HOST"] == "mailpit"


def test_rerun_follows_a_changed_host_but_keeps_secrets(tmp_path: Path) -> None:
    first = run(tmp_path, "203.0.113.7")
    second = run(tmp_path, "198.51.100.9")

    assert second["FRONTEND_URL"] == "http://198.51.100.9:8000"
    assert second["SECRET_KEY"] == first["SECRET_KEY"]


def test_acme_email_defaults_to_a_role_address_on_the_domain_not_a_personal_one(tmp_path: Path) -> None:
    env = run(tmp_path)

    assert env["ACME_EMAIL"] == "admin@vtt-transcribe.co.uk"


def test_acme_email_can_be_set_at_creation_and_is_kept_afterwards(tmp_path: Path) -> None:
    run(tmp_path, ACME_EMAIL="ops@example.test")

    assert run(tmp_path)["ACME_EMAIL"] == "ops@example.test"


def test_a_hostname_gets_https_links_without_a_port(tmp_path: Path) -> None:
    """Caddy terminates TLS on 443: the links the server emails must not point at :8000 or plain http."""
    env = run(tmp_path, "edge.vtt-transcribe.co.uk")

    assert env["FRONTEND_URL"] == "https://edge.vtt-transcribe.co.uk"
    assert env["VTT_PUBLIC_URL"] == "https://edge.vtt-transcribe.co.uk"


def test_an_existing_box_moves_from_its_address_to_the_hostname_and_back_is_stable(tmp_path: Path) -> None:
    first = run(tmp_path, "203.0.113.7")
    second = run(tmp_path, "edge.vtt-transcribe.co.uk")
    third = run(tmp_path, "edge.vtt-transcribe.co.uk")

    assert first["FRONTEND_URL"] == "http://203.0.113.7:8000"
    assert second["FRONTEND_URL"] == third["FRONTEND_URL"] == "https://edge.vtt-transcribe.co.uk"
    assert third["SECRET_KEY"] == first["SECRET_KEY"]
    assert (tmp_path / ".env").read_text().count("FRONTEND_URL=") == 1


def test_production_gets_its_own_generated_secrets_distinct_from_edges(tmp_path: Path) -> None:
    env = run(tmp_path)

    assert (len(env["PROD_SECRET_KEY"]), len(env["PROD_SESSION_SECRET"]), len(env["PROD_POSTGRES_PASSWORD"])) == (64, 64, 64)
    assert len(base64.urlsafe_b64decode(env["PROD_ENCRYPTION_KEY"])) == 32
    edge_secrets = {env["SECRET_KEY"], env["SESSION_SECRET"], env["ENCRYPTION_KEY"]}
    prod_secrets = {
        env["PROD_SECRET_KEY"],
        env["PROD_SESSION_SECRET"],
        env["PROD_ENCRYPTION_KEY"],
        env["PROD_POSTGRES_PASSWORD"],
    }
    assert len(prod_secrets) == 4
    assert not edge_secrets & prod_secrets


def test_production_smtp_is_a_placeholder_for_the_operator_never_mailpit(tmp_path: Path) -> None:
    """The host and sender stay empty (production will not start until they are set); nothing real is in the repo."""
    env = run(tmp_path)

    assert env["PROD_SMTP_HOST"] == ""
    assert env["PROD_SMTP_FROM"] == ""
    assert env["PROD_SMTP_PORT"] == "587"
    assert env["PROD_SMTP_STARTTLS"] == "true"
    assert "mailpit" not in "".join(v for k, v in env.items() if k.startswith("PROD_"))


def test_rerun_keeps_what_the_operator_filled_in_and_the_production_secrets(tmp_path: Path) -> None:
    first = run(tmp_path)
    fill_in(tmp_path, PROD_SMTP_HOST="smtp.example.test", PROD_SMTP_USER="mailer")

    second = run(tmp_path)

    assert second["PROD_SMTP_HOST"] == "smtp.example.test"
    assert second["PROD_SMTP_USER"] == "mailer"
    assert second["PROD_SECRET_KEY"] == first["PROD_SECRET_KEY"]
    assert (tmp_path / ".env").read_text().count("PROD_SMTP_USER=") == 1


def test_a_new_box_gets_both_maintenance_switches_off(tmp_path: Path) -> None:
    env = run(tmp_path)

    assert env["VTT_MAINTENANCE_PROD"] == "off"
    assert env["VTT_MAINTENANCE_EDGE"] == "off"


def test_the_single_switch_is_not_added_to_a_new_box(tmp_path: Path) -> None:
    assert "VTT_MAINTENANCE" not in run(tmp_path)


def test_a_box_in_maintenance_keeps_both_sites_in_maintenance(tmp_path: Path) -> None:
    """The live box only has VTT_MAINTENANCE=on: the new keys copy it, so a deploy never opens a site by itself."""
    seed_env(tmp_path, "VTT_MAINTENANCE=on\n")

    env = run(tmp_path)

    assert env["VTT_MAINTENANCE_PROD"] == "on"
    assert env["VTT_MAINTENANCE_EDGE"] == "on"
    assert env["VTT_MAINTENANCE"] == "on"  # left as it was


def test_only_the_missing_site_key_is_copied_from_the_single_switch(tmp_path: Path) -> None:
    seed_env(tmp_path, "VTT_MAINTENANCE=on\nVTT_MAINTENANCE_PROD=off\n")

    env = run(tmp_path)

    assert env["VTT_MAINTENANCE_PROD"] == "off"
    assert env["VTT_MAINTENANCE_EDGE"] == "on"


def test_the_site_switches_are_never_overwritten(tmp_path: Path) -> None:
    """The operator opens production by editing .env; a later deploy must not close it, or open edge, again."""
    seed_env(tmp_path, "VTT_MAINTENANCE=on\nVTT_MAINTENANCE_PROD=off\nVTT_MAINTENANCE_EDGE=on\n")

    run(tmp_path)
    env = run(tmp_path)

    text = (tmp_path / ".env").read_text()
    assert text.count("VTT_MAINTENANCE_PROD=") == 1
    assert text.count("VTT_MAINTENANCE_EDGE=") == 1
    assert (env["VTT_MAINTENANCE_PROD"], env["VTT_MAINTENANCE_EDGE"]) == ("off", "on")


def test_production_oauth_settings_are_empty_placeholders_the_operator_fills_in(tmp_path: Path) -> None:
    """Both providers start off (empty): production still starts, and no client secret is ever in the repo."""
    env = run(tmp_path)

    for key in ("PROD_GOOGLE_CLIENT_ID", "PROD_GOOGLE_CLIENT_SECRET", "PROD_GITHUB_CLIENT_ID", "PROD_GITHUB_CLIENT_SECRET"):
        assert env[key] == "", key


def test_rerun_never_overwrites_an_oauth_value_the_operator_set(tmp_path: Path) -> None:
    run(tmp_path)
    fill_in(tmp_path, PROD_GOOGLE_CLIENT_ID="abc.example.test")

    second = run(tmp_path)

    assert second["PROD_GOOGLE_CLIENT_ID"] == "abc.example.test"
    assert (tmp_path / ".env").read_text().count("PROD_GOOGLE_CLIENT_ID=") == 1


AWS_KEYS = (
    "PROD_MEDIA_AWS_ACCESS_KEY_ID",
    "PROD_MEDIA_AWS_SECRET_ACCESS_KEY",
    "OPS_AWS_ACCESS_KEY_ID",
    "OPS_AWS_SECRET_ACCESS_KEY",
)


def test_a_box_uses_the_instance_role_unless_told_otherwise(tmp_path: Path) -> None:
    env = run(tmp_path)

    assert env["VTT_AWS_AUTH"] == "role"
    assert not set(AWS_KEYS) & set(env)


def test_a_keys_box_gets_empty_places_for_its_two_keys_and_keeps_what_the_operator_fills_in(tmp_path: Path) -> None:
    first = run(tmp_path, VTT_AWS_AUTH="keys")
    fill_in(tmp_path, OPS_AWS_ACCESS_KEY_ID="AKIDEXAMPLE")

    second = run(tmp_path)  # a later deploy does not have to say it again

    assert [first[key] for key in AWS_KEYS] == ["", "", "", ""]
    assert second["VTT_AWS_AUTH"] == "keys"
    assert second["OPS_AWS_ACCESS_KEY_ID"] == "AKIDEXAMPLE"


def test_a_new_keys_box_starts_on_standby_and_an_ec2_box_does_not(tmp_path: Path) -> None:
    """The box beside a live one is always a keys box: it must be told to go live, never told to hold back."""
    (tmp_path / "ls").mkdir()
    (tmp_path / "ec2").mkdir()

    assert run(tmp_path / "ls", VTT_AWS_AUTH="keys")["VTT_STANDBY"] == "on"
    assert run(tmp_path / "ec2")["VTT_STANDBY"] == "off"


def test_a_deploy_never_changes_standby(tmp_path: Path) -> None:
    run(tmp_path, VTT_AWS_AUTH="keys")
    text = (tmp_path / ".env").read_text()
    (tmp_path / ".env").write_text(text.replace("VTT_STANDBY=on", "VTT_STANDBY=off"))

    assert run(tmp_path, VTT_AWS_AUTH="keys")["VTT_STANDBY"] == "off"
