"""Tests for deploy/aws-test/make-env.sh: the host-side generator of the edge stack's .env (secrets never leave the box)."""

import base64
import os
import subprocess
from pathlib import Path

from tests import AWS_TEST_DIR

SCRIPT = AWS_TEST_DIR / "make-env.sh"


def run(directory: Path, host: str = "203.0.113.7") -> dict[str, str]:
    """Run make-env.sh in directory and return the parsed .env."""
    subprocess.run([str(SCRIPT), host, str(directory)], check=True, capture_output=True)
    lines = (directory / ".env").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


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
    (tmp_path / ".env").write_text("SECRET_KEY=keepme\n")
    os.chmod(tmp_path / ".env", 0o600)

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
    subprocess.run(
        [str(SCRIPT), "203.0.113.7", str(tmp_path)],
        check=True,
        capture_output=True,
        env={**os.environ, "ACME_EMAIL": "ops@example.test"},
    )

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
