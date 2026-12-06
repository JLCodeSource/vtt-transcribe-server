"""The Caddyfile: edge is proxied to the server, production is proxied to its own server, HTTPS everywhere."""

import re

import pytest

from tests import AWS_TEST_DIR

CADDYFILE = AWS_TEST_DIR / "Caddyfile"
DOMAIN = "vtt-transcribe.co.uk"


def blocks() -> dict[str, str]:
    """{address or (snippet): body} for every top-level block of the Caddyfile."""
    return dict(re.findall(r"^(\S+) \{\n(.*?)^\}", CADDYFILE.read_text(), flags=re.DOTALL | re.MULTILINE))


@pytest.fixture
def sites() -> dict[str, str]:
    """{site address: block body}. Caddy serves HTTPS, and redirects HTTP to it, for every named site by default."""
    return {address: body for address, body in blocks().items() if not address.startswith("(")}  # (snippets) are not sites


def test_edge_is_proxied_to_the_server_container(sites: dict[str, str]) -> None:
    assert "reverse_proxy server:8000" in sites[f"edge.{DOMAIN}"]


def test_production_is_proxied_to_the_prod_server_on_its_own_network(sites: dict[str, str]) -> None:
    """The apex used to answer a 503 'coming soon'; now it reaches the release server (alias prod-server, compose.prod.yml)."""
    assert "reverse_proxy prod-server:8000" in sites[DOMAIN]
    assert "503" not in sites[DOMAIN]


def test_www_redirects_permanently_to_the_apex(sites: dict[str, str]) -> None:
    assert f"redir https://{DOMAIN}{{uri}} permanent" in sites[f"www.{DOMAIN}"]


def test_every_site_sends_hsts(sites: dict[str, str]) -> None:
    assert len(sites) == 3
    for address, body in sites.items():
        assert "import hsts" in body, address
    assert "Strict-Transport-Security" in CADDYFILE.read_text()


def test_the_acme_email_is_read_from_the_environment_never_written_in_the_file() -> None:
    text = CADDYFILE.read_text()

    assert "email {$ACME_EMAIL}" in text
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)  # no address; a bare "@" names a Caddy matcher


def test_forwarded_headers_from_clients_are_not_trusted() -> None:
    """The server trusts X-Forwarded-For from Caddy only because Caddy overwrites it: never add trusted_proxies."""
    directives = [line for line in CADDYFILE.read_text().splitlines() if not line.lstrip().startswith("#")]

    assert "trusted_proxies" not in "\n".join(directives)


@pytest.fixture
def maintenance() -> str:
    """The body of the (maintenance) snippet: the switch every proxied site imports."""
    return blocks().get("(maintenance)", "")


def test_maintenance_is_switched_by_its_argument_so_each_site_passes_its_own_switch(maintenance: str) -> None:
    """{$VAR} is substituted when the Caddyfile is parsed, so a change applies when Caddy is recreated; unset is off."""
    assert 'expression `"{args[0]}" == "on"`' in maintenance
    assert "VTT_MAINTENANCE" not in maintenance  # the sites choose which switch applies, the snippet never reads one


def test_maintenance_spares_health_so_the_uptime_checks_still_see_the_real_server(maintenance: str) -> None:
    assert "not path /health" in maintenance


def test_maintenance_answers_503_with_retry_after_and_no_caching(maintenance: str) -> None:
    assert re.search(r"^\t\t\tHTML 503$", maintenance, flags=re.MULTILINE)
    assert re.search(r"header Retry-After \d+", maintenance)
    assert "header Cache-Control no-store" in maintenance
    assert 'header Content-Type "text/html; charset=utf-8"' in maintenance
    assert "vtt-transcribe is down for maintenance" in maintenance


def test_the_maintenance_page_is_self_contained(maintenance: str) -> None:
    """Nothing to fetch from the servers behind it (they may be stopped) or from anywhere else."""
    assert "respond <<HTML" in maintenance
    page = maintenance.split("<<HTML", 1)[1]

    for loads in ("src=", "href=", "<link", "<script", "url("):
        assert loads not in page, loads


def test_edge_has_its_own_switch_read_when_caddy_loads_its_config(sites: dict[str, str]) -> None:
    assert "import maintenance {$VTT_MAINTENANCE_EDGE:off}" in sites[f"edge.{DOMAIN}"]


def test_production_has_its_own_switch_read_when_caddy_loads_its_config(sites: dict[str, str]) -> None:
    assert "import maintenance {$VTT_MAINTENANCE_PROD:off}" in sites[DOMAIN]


def test_neither_site_reads_the_other_sites_switch(sites: dict[str, str]) -> None:
    assert "VTT_MAINTENANCE_PROD" not in sites[f"edge.{DOMAIN}"]
    assert "VTT_MAINTENANCE_EDGE" not in sites[DOMAIN]


def test_www_keeps_redirecting_to_the_apex_which_carries_the_maintenance_page(sites: dict[str, str]) -> None:
    """www only redirects: in maintenance the visitor lands on the apex's 503 page, so www needs no switch of its own."""
    www = sites[f"www.{DOMAIN}"]

    assert "import maintenance" not in www
    assert "reverse_proxy" not in www


def test_caddy_keeps_no_access_log_so_query_strings_are_never_written() -> None:
    """Characterisation: Caddy logs requests only where a `log` directive turns access logging on, and none does.

    Tickets are short-lived and single-purpose, but a URL is still better unlogged. Anyone adding a `log` directive must
    also delete the query from the logged URI (``request>uri query { delete ticket }``) and update this test.
    """
    assert not re.search(r"^\s*log\b", CADDYFILE.read_text(), flags=re.MULTILINE)
