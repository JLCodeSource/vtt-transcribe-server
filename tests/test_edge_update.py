"""update.sh keeps the HTTPS front running next to the server."""

from tests import AWS_TEST_DIR


def test_the_poller_brings_up_caddy_with_the_server() -> None:
    """Caddy is pinned and never pulled by the poller, but a fresh deploy (or a crashed stack) must start it."""
    up = next(line for line in (AWS_TEST_DIR / "update.sh").read_text().splitlines() if " up -d" in line)

    assert "server" in up
    assert "caddy" in up
