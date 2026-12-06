"""CORS: no cross-origin access unless an origin is listed in CORS_ORIGINS, and never ``*`` with credentials."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from vtt_server.cors import configure_cors

LISTED = "https://app.example.test"
FOREIGN = "https://evil.example.test"


def _client(raw: str | None) -> TestClient:
    app = FastAPI()

    @app.get("/ping")
    def ping() -> dict[str, bool]:
        return {"ok": True}

    configure_cors(app, raw)
    return TestClient(app)


def test_a_listed_origin_is_allowed_with_credentials() -> None:
    reply = _client(f"{LISTED}, https://other.example.test").get("/ping", headers={"Origin": LISTED})
    assert reply.headers["access-control-allow-origin"] == LISTED
    assert reply.headers["access-control-allow-credentials"] == "true"


def test_a_foreign_origin_gets_no_cors_headers() -> None:
    reply = _client(LISTED).get("/ping", headers={"Origin": FOREIGN})
    assert "access-control-allow-origin" not in reply.headers


@pytest.mark.parametrize("raw", [None, "", " , "])
def test_by_default_no_origin_is_allowed(raw: str | None) -> None:
    reply = _client(raw).get("/ping", headers={"Origin": LISTED})
    assert "access-control-allow-origin" not in reply.headers


def test_a_preflight_from_a_foreign_origin_is_refused() -> None:
    headers = {"Origin": FOREIGN, "Access-Control-Request-Method": "POST"}
    reply = _client(LISTED).options("/ping", headers=headers)
    assert "access-control-allow-origin" not in reply.headers


@pytest.mark.parametrize("raw", ["*", f"{LISTED},*", " * "])
def test_a_wildcard_is_refused_at_start_up(raw: str) -> None:
    with pytest.raises(ValueError, match="CORS_ORIGINS"):
        _client(raw)


def test_the_real_app_allows_no_foreign_origin_by_default() -> None:
    from vtt_server.app import app

    reply = TestClient(app).get("/health", headers={"Origin": FOREIGN})
    assert "access-control-allow-origin" not in reply.headers
    preflight = TestClient(app).options(
        "/health", headers={"Origin": FOREIGN, "Access-Control-Request-Method": "GET"}
    )
    assert "access-control-allow-origin" not in preflight.headers
