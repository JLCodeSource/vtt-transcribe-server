"""JSON and form routes have an overall body cap too, enforced before the body is parsed."""

import importlib
import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

TWO_MB = 2 * 1024 * 1024
JSON_HEADERS = {"content-type": "application/json"}


@pytest.fixture
def client() -> TestClient:
    return TestClient(importlib.import_module("vtt_server.app").app)


@pytest.fixture
def parse_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Records every time a request body is parsed as JSON (what FastAPI does for a model parameter)."""
    calls: list[int] = []
    original = Request.json

    async def spy(self: Request) -> object:
        calls.append(1)
        return await original(self)

    monkeypatch.setattr(Request, "json", spy)
    return calls


def big_json() -> bytes:
    return json.dumps({"email": "a@example.com", "padding": "x" * TWO_MB}).encode()


@pytest.mark.parametrize(
    ("method", "path"),
    [("post", "/auth/register"), ("put", "/api/profile/openai-key"), ("patch", "/api/profile")],
)
def test_declared_oversize_json_body_is_refused_before_parsing(
    client: TestClient, parse_calls: list[int], method: str, path: str
) -> None:
    response = getattr(client, method)(path, content=big_json(), headers=JSON_HEADERS)

    assert response.status_code == 413
    assert "too large" in response.json()["detail"].lower()
    assert parse_calls == []


def test_oversize_form_body_is_refused(client: TestClient) -> None:
    response = client.post("/auth/token", data={"username": "a@example.com", "password": "x" * TWO_MB})

    assert response.status_code == 413


def test_oversize_body_without_content_length_is_cut_off_while_streaming(client: TestClient) -> None:
    def body() -> Iterator[bytes]:  # no Content-Length: sent chunked
        yield b'{"email": "a@example.com", "padding": "'
        for _ in range(4):
            yield b"x" * (512 * 1024)
        yield b'"}'

    response = client.post("/auth/register", content=body(), headers=JSON_HEADERS)

    assert response.status_code == 413


def test_small_json_body_is_not_refused(client: TestClient) -> None:
    response = client.post("/auth/register", json={"email": "not-an-email"})

    assert response.status_code != 413


def test_the_limit_is_configurable_from_the_environment(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VTT_MAX_BODY_SIZE", str(4 * 1024 * 1024))
    allowed = client.post("/auth/register", content=big_json(), headers=JSON_HEADERS)
    monkeypatch.setenv("VTT_MAX_BODY_SIZE", "16")
    refused = client.post("/auth/register", json={"email": "someone@example.com"})

    assert allowed.status_code != 413
    assert refused.status_code == 413


@pytest.mark.parametrize("value", ["", "lots", "0", "-5"])
def test_a_bad_limit_falls_back_to_the_default(client: TestClient, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("VTT_MAX_BODY_SIZE", value)

    assert client.post("/auth/register", content=big_json(), headers=JSON_HEADERS).status_code == 413
    assert client.post("/auth/register", json={"email": "not-an-email"}).status_code != 413


def test_get_requests_are_not_limited(client: TestClient) -> None:
    assert client.request("GET", "/", content=big_json()).status_code != 413
