"""Oversized request bodies are refused before Starlette's multipart parser spools them to disk."""

import importlib
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from starlette.formparsers import MultiPartParser

pytestmark = pytest.mark.usefixtures("fake_auth")

UPLOAD_PATHS = ["/api/transcribe", "/api/diarize", "/api/detect-language"]


@pytest.fixture
def parser_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Records every time the multipart parser runs (it is what spools a body to a temp file on disk)."""
    calls: list[int] = []
    original = MultiPartParser.parse

    async def spy(self):  # type: ignore[no-untyped-def]
        calls.append(1)
        return await original(self)

    monkeypatch.setattr(MultiPartParser, "parse", spy)
    monkeypatch.setattr("vtt_server.routes.transcription.MAX_FILE_SIZE", 1024)
    return calls


@pytest.mark.parametrize("path", UPLOAD_PATHS)
def test_declared_oversize_body_is_refused_before_parsing(path: str, parser_calls: list[int]) -> None:
    client = TestClient(importlib.import_module("vtt_server.app").app)
    files = {"file": ("big.mp3", b"x" * (3 * 1024 * 1024), "audio/mpeg")}

    response = client.post(path, files=files, data={"api_key": "k"})

    assert response.status_code == 413
    assert parser_calls == []


@pytest.mark.usefixtures("parser_calls")
def test_oversize_body_without_content_length_is_cut_off_while_streaming() -> None:
    client = TestClient(importlib.import_module("vtt_server.app").app)

    def body() -> Iterator[bytes]:  # no Content-Length: sent chunked
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.mp3"\r\n\r\n'
        for _ in range(8):
            yield b"x" * (512 * 1024)

    response = client.post("/api/transcribe", content=body(), headers={"content-type": "multipart/form-data; boundary=b"})

    assert response.status_code == 413
