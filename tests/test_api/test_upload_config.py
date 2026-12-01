"""The upload size setting: MAX_UPLOAD_SIZE (bytes), default 4 GiB, junk or non-positive values fall back to the default."""

import importlib

import pytest


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, 4 * 1024**3),
        ("", 4 * 1024**3),
        ("1048576", 1048576),
        ("abc", 4 * 1024**3),
        ("0", 4 * 1024**3),
        ("-5", 4 * 1024**3),
    ],
)
def test_configured_max_upload(monkeypatch: pytest.MonkeyPatch, value: str | None, expected: int) -> None:
    tx = importlib.import_module("vtt_server.routes.transcription")
    if value is None:
        monkeypatch.delenv("MAX_UPLOAD_SIZE", raising=False)
    else:
        monkeypatch.setenv("MAX_UPLOAD_SIZE", value)
    assert tx._configured_max_upload() == expected
