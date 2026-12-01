"""The JWT signing key and algorithm are checked when the server starts, so a weak setup refuses to run."""

import importlib
import warnings
from collections.abc import Iterator

import pytest

from tests import TEST_SECRET_KEY
from vtt_server import auth

ENCRYPTION_KEY = "NIiQ9PoBLY9fpqc_kWzhCE1EvcCpRzSZu9FT339Mz2k="


@pytest.fixture(autouse=True)
def _restore_auth_module() -> Iterator[None]:
    yield
    mp = pytest.MonkeyPatch()
    mp.setenv("SECRET_KEY", TEST_SECRET_KEY)
    mp.setenv("JWT_ALGORITHM", "")
    try:
        importlib.reload(auth)
    finally:
        mp.undo()


def load(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    for name in ("SECRET_KEY", "JWT_ALGORITHM", "VTT_TRANSCRIBE_DEV_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENCRYPTION_KEY", ENCRYPTION_KEY)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    importlib.reload(auth)


def test_a_short_secret_key_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RuntimeError, match="at least 32 bytes"):
        load(monkeypatch, SECRET_KEY="x" * 31)


@pytest.mark.parametrize("algorithm", ["HS256", "HS384", "HS512"])
def test_a_32_byte_secret_key_works_with_every_hmac_algorithm(monkeypatch: pytest.MonkeyPatch, algorithm: str) -> None:
    load(monkeypatch, SECRET_KEY="x" * 32, JWT_ALGORITHM=algorithm)
    assert algorithm == auth.ALGORITHM


@pytest.mark.parametrize("algorithm", ["none", "NONE", "RS256", "PS512", "EdDSA", "HS1"])
def test_only_hmac_algorithms_are_accepted(monkeypatch: pytest.MonkeyPatch, algorithm: str) -> None:
    with pytest.raises(RuntimeError, match="JWT_ALGORITHM"):
        load(monkeypatch, SECRET_KEY=TEST_SECRET_KEY, JWT_ALGORITHM=algorithm)


def test_the_development_key_is_long_enough_for_hs512_and_signs_without_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    load(monkeypatch, VTT_TRANSCRIBE_DEV_MODE="1")
    assert len(auth.SECRET_KEY.encode()) >= 64  # type: ignore[union-attr]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        auth.create_access_token({"sub": "alice"})


def test_the_development_key_is_refused_outside_development_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    load(monkeypatch, VTT_TRANSCRIBE_DEV_MODE="1")
    development_key = auth.SECRET_KEY
    with pytest.raises(RuntimeError, match="development"):
        load(monkeypatch, SECRET_KEY=development_key)  # type: ignore[arg-type]
