"""The box's sshd hardening drop-in (deploy/aws-test/sshd-hardening.conf). Its installation: test_harden_host.py."""

from tests import AWS_TEST_DIR as FOLDER


def settings() -> dict[str, str]:
    lines = (FOLDER / "sshd-hardening.conf").read_text().splitlines()
    return dict(line.split(None, 1) for line in lines if line.strip() and not line.startswith("#"))


def test_drop_in_forbids_root_and_password_logins() -> None:
    assert settings() == {
        "PermitRootLogin": "no",
        "PasswordAuthentication": "no",
        "KbdInteractiveAuthentication": "no",
    }
