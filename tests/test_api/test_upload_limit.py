"""Oversized request bodies are refused before Starlette's multipart parser spools them to disk."""

import importlib
import pkgutil
import typing
from collections.abc import Iterator
from typing import Annotated

import pytest
from fastapi import File, UploadFile
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.formparsers import MultiPartParser

from vtt_server import routes as routes_package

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


def _upload_routes() -> list[APIRoute]:
    """Every POST route in ``vtt_server.routes`` whose endpoint takes an ``UploadFile``, found from its signature."""
    found: list[APIRoute] = []
    for module_info in pkgutil.iter_modules(routes_package.__path__):
        router = getattr(importlib.import_module(f"{routes_package.__name__}.{module_info.name}"), "router", None)
        found += [
            route
            for route in getattr(router, "routes", [])
            if isinstance(route, APIRoute)
            and "POST" in route.methods
            and UploadFile in typing.get_type_hints(route.endpoint).values()
        ]
    return found


def test_the_walk_finds_the_known_upload_routes() -> None:
    assert {route.path for route in _upload_routes()} >= set(UPLOAD_PATHS)


@pytest.mark.usefixtures("parser_calls")
def test_every_upload_route_in_the_app_is_size_limited() -> None:
    """A new ``UploadFile`` route must not need anyone to remember a list: each one refuses an oversize body."""
    client = TestClient(importlib.import_module("vtt_server.app").app)
    big = {"file": ("big.mp3", b"x" * (3 * 1024 * 1024), "audio/mpeg")}

    unprotected = [r.path for r in _upload_routes() if client.post(r.path, files=big).status_code != 413]

    assert unprotected == []


@pytest.mark.usefixtures("parser_calls")
def test_an_upload_route_added_later_is_size_limited() -> None:
    app = importlib.import_module("vtt_server.app").app

    async def dummy_upload(file: Annotated[UploadFile, File()]) -> dict[str, str]:
        return {"name": file.filename or ""}

    app.router.add_api_route("/api/_dummy-upload", dummy_upload, methods=["POST"])
    added = app.router.routes[-1]
    app.openapi_schema = None
    try:
        response = TestClient(app).post(
            "/api/_dummy-upload", files={"file": ("big.mp3", b"x" * (3 * 1024 * 1024), "audio/mpeg")}
        )
    finally:
        app.router.routes.remove(added)
        app.openapi_schema = None

    assert response.status_code == 413
