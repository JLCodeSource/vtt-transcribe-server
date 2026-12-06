"""CORS: no cross-origin access unless an origin is listed in CORS_ORIGINS, and never ``*`` with credentials."""

import re
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests import EDGE_COMPOSE, PROD_COMPOSE
from vtt_server.app import app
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
    reply = TestClient(app).get("/health", headers={"Origin": FOREIGN})
    assert "access-control-allow-origin" not in reply.headers
    preflight = TestClient(app).options(
        "/health", headers={"Origin": FOREIGN, "Access-Control-Request-Method": "GET"}
    )
    assert "access-control-allow-origin" not in preflight.headers


def test_production_and_edge_set_no_extra_origins() -> None:
    """Characterisation: Caddy serves the UI and API from one origin, so neither box lists a CORS origin."""
    for path in (EDGE_COMPOSE, PROD_COMPOSE):
        stack = yaml.safe_load(path.read_text())
        assert "CORS_ORIGINS" not in stack["services"]["server"]["environment"], path.name
    assert "CORS_ORIGINS" not in (EDGE_COMPOSE.parent / "make-env.sh").read_text()


def test_the_shipped_dev_config_allows_no_origin_by_default() -> None:
    """The Vite dev server proxies /api, so even local development needs no CORS origin."""
    import re
    from pathlib import Path

    root = Path(__file__).parent.parent
    compose = yaml.safe_load((root / "docker-compose.yml").read_text())
    assert compose["services"]["api"]["environment"]["CORS_ORIGINS"] == "${CORS_ORIGINS:-}"
    assert re.search(r'^CORS_ORIGINS=("")?$', (root / ".env.example").read_text(), re.M)
