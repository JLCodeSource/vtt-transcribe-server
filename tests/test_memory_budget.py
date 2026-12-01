"""The 2 GB t3.small budget: every container is capped, the caps fit RAM plus swap, and production can run a job.

Numbers come from the 2026-12-01 measurement (bead vtt-prod-sizing, docs/AWS_EDGE.md "What fits in 2 GB").
"""

import re

import pytest
import yaml

from tests import AWS_TEST_DIR, EDGE_COMPOSE, PROD_COMPOSE

BUDGET = AWS_TEST_DIR / "memory-budget.yml"


@pytest.fixture
def budget() -> dict:
    return yaml.safe_load(BUDGET.read_text())


def _megabytes(limit: str) -> int:
    match = re.fullmatch(r"(\d+)m", limit)
    assert match, f"mem_limit {limit!r} must be written in whole megabytes, like 600m"
    return int(match[1])


def test_every_edge_container_is_capped_at_its_budgeted_size(budget: dict) -> None:
    services = yaml.safe_load(EDGE_COMPOSE.read_text())["services"]

    for name, service in services.items():
        assert _megabytes(service["mem_limit"]) == budget["limits_mb"].get(f"edge-{name}"), name


def test_every_production_container_is_capped_at_its_budgeted_size(budget: dict) -> None:
    services = yaml.safe_load(PROD_COMPOSE.read_text())["services"]

    for name, service in services.items():
        assert _megabytes(service["mem_limit"]) == budget["limits_mb"].get(f"prod-{name}"), name


def test_production_server_may_hold_the_peak_of_a_ten_minute_local_job(budget: dict) -> None:
    assert budget["limits_mb"].get("prod-server", 0) >= budget["measured_peak_mb"]["local_10min_base_job"]


def test_the_caps_fit_in_ram_plus_swap_so_the_host_never_ooms(budget: dict) -> None:
    wanted = sum(budget["limits_mb"].values()) + budget["os_reserve_mb"]

    assert wanted <= budget["host_ram_mb"] + budget["swap_mb"]
