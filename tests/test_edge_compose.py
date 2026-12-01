"""The edge box's compose file trusts forwarded headers from the reverse proxy's fixed address and nobody else."""

import ipaddress

import pytest
import yaml

from tests import AWS_TEST_DIR

COMPOSE = AWS_TEST_DIR / "compose.yml"


@pytest.fixture
def stack() -> dict:
    return yaml.safe_load(COMPOSE.read_text())


@pytest.fixture
def proxy_ip(stack: dict) -> str:
    return stack["services"]["caddy"]["networks"]["edge"]["ipv4_address"]


def test_server_trusts_only_the_proxys_fixed_address(stack: dict, proxy_ip: str) -> None:
    allowed = stack["services"]["server"]["environment"]["FORWARDED_ALLOW_IPS"]

    assert allowed == proxy_ip
    assert "*" not in allowed


def test_the_proxy_address_sits_in_a_fixed_subnet_shared_with_the_server(stack: dict, proxy_ip: str) -> None:
    subnet = stack["networks"]["edge"]["ipam"]["config"][0]["subnet"]

    assert ipaddress.ip_address(proxy_ip) in ipaddress.ip_network(subnet)
    assert "edge" in stack["services"]["server"]["networks"]


def test_the_proxy_stub_takes_no_host_ports_and_waits_for_the_https_bead(stack: dict) -> None:
    """Edge never takes 80/443 (production's Caddy does); the stub only holds the address until vtt-c7f."""
    caddy = stack["services"]["caddy"]

    assert "ports" not in caddy
    assert caddy["profiles"] == ["proxy"]


def test_the_edge_server_is_capped_so_it_leaves_room_for_production_on_2_gb(stack: dict) -> None:
    """Measured 2026-12-01 (bead vtt-prod-sizing): a 10-minute local job peaks at ~1.1 GB, so edge may not hold 1.5 GB."""
    server = stack["services"]["server"]

    assert server["mem_limit"] == "600m"
    assert server["environment"]["VTT_LOCAL_MODEL"] == "tiny"  # test data: the cheapest model is enough on edge
