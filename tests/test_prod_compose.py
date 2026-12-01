"""The production stack (compose project vtt-prod): pinned release image, its own PostgreSQL, real SMTP, behind Caddy."""

import ipaddress
import re

import pytest
import yaml

from tests import EDGE_COMPOSE, PROD_COMPOSE


@pytest.fixture
def prod() -> dict:
    return yaml.safe_load(PROD_COMPOSE.read_text())


@pytest.fixture
def edge() -> dict:
    return yaml.safe_load(EDGE_COMPOSE.read_text())


def test_production_is_its_own_compose_project_with_volumes_edge_does_not_share(prod: dict, edge: dict) -> None:
    assert prod["name"] == "vtt-prod"
    assert prod["name"] != edge["name"]
    assert {"pgdata", "data", "models", "jobs", "uploads"} <= set(prod["volumes"])


def test_the_server_image_is_a_release_tag_read_from_the_one_pinned_variable(prod: dict) -> None:
    """Never `edge` or `latest`: the tag comes from VTT_SERVER_TAG (prod-release.env, the only place it is set)."""
    image = prod["services"]["server"]["image"]

    assert image == "ghcr.io/jlcodesource/vtt-transcribe-server:${VTT_SERVER_TAG:?set by update-prod.sh}"


def test_production_uses_its_own_pinned_postgresql(prod: dict) -> None:
    """The server supports PostgreSQL (asyncpg is a dependency): production gets a real database, not SQLite."""
    db = prod["services"]["db"]
    server = prod["services"]["server"]

    assert re.fullmatch(r"postgres:\d+\.\d+-alpine", db["image"])
    assert "pgdata:/var/lib/postgresql/data" in db["volumes"]
    assert server["environment"]["DATABASE_URL"].startswith("postgresql://vtt:${PROD_POSTGRES_PASSWORD}@db:5432/")
    assert "ports" not in db


def test_nothing_in_production_publishes_a_host_port(prod: dict) -> None:
    """Caddy is the only way in: the server and the database are reached over compose networks."""
    for name, service in prod["services"].items():
        assert "ports" not in service, name


def test_the_server_trusts_forwarded_headers_from_caddys_prod_address_only(prod: dict, edge: dict) -> None:
    caddy_address = edge["services"]["caddy"]["networks"]["prod"]["ipv4_address"]
    allowed = prod["services"]["server"]["environment"]["FORWARDED_ALLOW_IPS"]

    assert allowed == caddy_address
    assert ipaddress.ip_address(caddy_address) in ipaddress.ip_network(edge["networks"]["prod"]["ipam"]["config"][0]["subnet"])


def test_caddy_reaches_the_prod_server_on_a_network_edge_does_not_use(prod: dict, edge: dict) -> None:
    proxy = prod["networks"]["proxy"]

    assert proxy == {"external": True, "name": "vtt-edge_prod"}
    assert prod["services"]["server"]["networks"]["proxy"]["aliases"] == ["prod-server"]
    assert "prod" not in edge["services"]["server"]["networks"]


def test_production_reads_its_own_secrets_and_real_smtp_from_the_boxs_env(prod: dict) -> None:
    """No env_file (edge's secrets and Mailpit must not leak in); every value is a PROD_ variable from the box's .env."""
    server = prod["services"]["server"]
    env = server["environment"]

    assert "env_file" not in server
    assert "mailpit" not in prod["services"]
    assert env["ENVIRONMENT"] == "production"
    for key in ("SECRET_KEY", "SESSION_SECRET", "ENCRYPTION_KEY", "SMTP_HOST", "SMTP_FROM"):
        assert env[key].startswith("${PROD_" + key), key
        assert ":?" in env[key], key  # unset or empty: compose refuses to start rather than run without it


def test_production_runs_the_budgeted_model_and_hostname(prod: dict) -> None:
    env = prod["services"]["server"]["environment"]

    assert env["VTT_LOCAL_MODEL"] == "base"
    assert env["FRONTEND_URL"] == env["VTT_PUBLIC_URL"] == "https://vtt-transcribe.co.uk"
