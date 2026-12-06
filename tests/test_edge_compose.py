"""The edge box's compose file trusts forwarded headers from the reverse proxy's fixed address and nobody else."""

import ipaddress
import re

import pytest
import yaml

from tests import EDGE_COMPOSE, PROD_COMPOSE


@pytest.fixture
def stack() -> dict:
    return yaml.safe_load(EDGE_COMPOSE.read_text())


@pytest.fixture
def proxy_ip(stack: dict) -> str:
    return stack["services"]["caddy"]["networks"]["edge"]["ipv4_address"]


def test_server_trusts_only_the_proxys_fixed_address(stack: dict, proxy_ip: str) -> None:
    allowed = stack["services"]["server"]["environment"]["FORWARDED_ALLOW_IPS"]

    assert allowed == proxy_ip
    assert "*" not in allowed


def test_the_server_is_not_published_beyond_loopback(stack: dict) -> None:
    """Caddy reaches the server on the edge network; the only host binding is loopback, for an ssh tunnel."""
    ports = stack["services"]["server"].get("ports", [])

    assert ports == ["127.0.0.1:8000:8000"]


def test_the_server_binding_cannot_be_widened_from_the_environment() -> None:
    """The old EDGE_BIND=0.0.0.0 default is gone: a stray variable in .env must not reopen the port."""
    assert "EDGE_BIND" not in EDGE_COMPOSE.read_text()


def test_the_proxy_address_sits_in_a_fixed_subnet_shared_with_the_server(stack: dict, proxy_ip: str) -> None:
    subnet = stack["networks"]["edge"]["ipam"]["config"][0]["subnet"]

    assert ipaddress.ip_address(proxy_ip) in ipaddress.ip_network(subnet)
    assert "edge" in stack["services"]["server"]["networks"]


def test_caddy_is_the_https_front_on_the_hosts_80_and_443(stack: dict) -> None:
    """Edge and production both sit behind this one Caddy, so it owns 80/443 and is always on."""
    caddy = stack["services"]["caddy"]

    assert "profiles" not in caddy
    assert sorted(caddy["ports"]) == ["443:443", "80:80"]
    assert caddy["mem_limit"] == "100m"


def test_the_caddy_image_is_pinned_to_an_exact_version(stack: dict) -> None:
    assert re.fullmatch(r"caddy:\d+\.\d+\.\d+(-alpine)?", stack["services"]["caddy"]["image"])


def test_certificates_survive_a_restart_in_a_named_volume(stack: dict) -> None:
    """Let's Encrypt rate-limits issuance: losing caddy_data on a redeploy would re-order every certificate."""
    caddy = stack["services"]["caddy"]

    assert "caddy_data:/data" in caddy["volumes"]
    assert "caddy_data" in stack["volumes"]


def test_the_caddyfile_is_mounted_read_only_and_the_acme_email_comes_from_env(stack: dict) -> None:
    """The email is set on the box (make-env.sh), never written into the repo."""
    caddy = stack["services"]["caddy"]

    assert "./Caddyfile:/etc/caddy/Caddyfile:ro" in caddy["volumes"]
    assert caddy["environment"]["ACME_EMAIL"].startswith("${ACME_EMAIL")
    assert "@" not in caddy["environment"]["ACME_EMAIL"]


def test_the_edge_server_is_capped_so_it_leaves_room_for_production_on_2_gb(stack: dict) -> None:
    """Measured 2026-12-01 (bead vtt-prod-sizing): a 10-minute local job peaks at ~1.1 GB, so edge may not hold 1.5 GB."""
    server = stack["services"]["server"]

    assert server["mem_limit"] == "600m"
    assert server["environment"]["VTT_LOCAL_MODEL"] == "tiny"  # test data: the cheapest model is enough on edge


def test_the_edge_server_caps_every_ffmpeg_call_like_production(stack: dict) -> None:
    assert stack["services"]["server"]["environment"]["VTT_FFMPEG_TIMEOUT"] == "3600"


def test_production_publishes_no_host_port() -> None:
    """Characterisation: the production stack is reached only through Caddy (its `prod` network), like edge."""
    stack = yaml.safe_load(PROD_COMPOSE.read_text())

    assert all("ports" not in service for service in stack["services"].values())


@pytest.mark.parametrize("site", ["PROD", "EDGE"])
def test_caddy_gets_each_sites_maintenance_switch_falling_back_to_the_old_single_switch(stack: dict, site: str) -> None:
    """The Caddyfile reads these at load; being in caddy's environment, a change makes compose recreate it. A box whose
    .env only has VTT_MAINTENANCE keeps that state for both sites, and a box with neither is off."""
    environment = stack["services"]["caddy"]["environment"]

    assert environment[f"VTT_MAINTENANCE_{site}"] == f"${{VTT_MAINTENANCE_{site}:-${{VTT_MAINTENANCE:-off}}}}"


def test_caddy_no_longer_gets_the_single_switch_itself(stack: dict) -> None:
    """The Caddyfile reads only the per-site keys: compose resolves the fallback, so Caddy needs no third value."""
    assert "VTT_MAINTENANCE" not in stack["services"]["caddy"]["environment"]
