"""The box's sshd hardening drop-in (deploy/aws-test/sshd-hardening.conf) and its installation by deploy.sh."""

from pathlib import Path

FOLDER = Path(__file__).parent.parent / "deploy" / "aws-test"


def deploy_script() -> str:
    return (FOLDER / "deploy.sh").read_text()


def settings() -> dict[str, str]:
    lines = (FOLDER / "sshd-hardening.conf").read_text().splitlines()
    return dict(line.split(None, 1) for line in lines if line.strip() and not line.startswith("#"))


def test_drop_in_forbids_root_and_password_logins() -> None:
    assert settings() == {
        "PermitRootLogin": "no",
        "PasswordAuthentication": "no",
        "KbdInteractiveAuthentication": "no",
    }


def test_deploy_installs_it_and_validates_before_reloading_sshd() -> None:
    script = deploy_script()

    assert "sshd-hardening.conf" in script
    assert script.index("sshd -t") < script.index("systemctl reload ssh")


def test_deploy_removes_the_drop_in_when_sshd_rejects_it() -> None:
    """A drop-in that fails `sshd -t` must not stay installed: the next sshd restart or reboot would lock us out."""
    script = deploy_script()
    check = next(line for line in script.splitlines() if "sshd -t" in line)
    assert "||" in check
    assert "rm -f" in check
    assert "10-vtt-hardening.conf" in check
