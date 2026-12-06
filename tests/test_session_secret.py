"""SESSION_SECRET signs the OAuth state cookie, so a short one is refused and production must set one."""

import pytest

from vtt_server.session_secret import MIN_SESSION_SECRET_LENGTH, resolve_session_secret

LONG = "s" * MIN_SESSION_SECRET_LENGTH


def test_a_long_enough_secret_is_used_as_given() -> None:
    assert resolve_session_secret(LONG, "production") == LONG
    assert resolve_session_secret(LONG, "development") == LONG


@pytest.mark.parametrize("environment", ["development", "staging", "production"])
def test_a_short_secret_is_refused_in_every_environment(environment: str) -> None:
    with pytest.raises(RuntimeError, match="at least 32 characters"):
        resolve_session_secret("s" * (MIN_SESSION_SECRET_LENGTH - 1), environment)


@pytest.mark.parametrize("missing", [None, ""])
def test_production_refuses_to_start_without_one(missing: str | None) -> None:
    with pytest.raises(RuntimeError, match="SESSION_SECRET must be set"):
        resolve_session_secret(missing, "production")


@pytest.mark.parametrize("environment", ["development", "staging"])
def test_outside_production_a_missing_secret_falls_back_to_a_random_one(
    environment: str, caplog: pytest.LogCaptureFixture
) -> None:
    first = resolve_session_secret(None, environment)
    second = resolve_session_secret(None, environment)
    assert len(first) >= MIN_SESSION_SECRET_LENGTH
    assert first != second
    assert "SESSION_SECRET not set" in caplog.text
