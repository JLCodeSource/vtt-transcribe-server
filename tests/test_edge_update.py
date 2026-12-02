"""update.sh keeps the HTTPS front running next to the server."""

from tests import AWS_TEST_DIR


def poller_up_line() -> str:
    """The `docker compose ... up -d` line of update.sh: what the poller (re)creates every 5 minutes."""
    return next(line for line in (AWS_TEST_DIR / "update.sh").read_text().splitlines() if " up -d" in line)


def test_the_poller_brings_up_caddy_with_the_server() -> None:
    """Caddy is pinned and never pulled by the poller, but a fresh deploy (or a crashed stack) must start it."""
    up = poller_up_line()

    assert "server" in up
    assert "caddy" in up


def test_the_poller_lets_compose_recreate_caddy_when_its_environment_changes() -> None:
    """The maintenance switch reaches Caddy only by recreating it: compose does that when VTT_MAINTENANCE changes."""
    up = poller_up_line()

    assert "--no-recreate" not in up
